import time
import requests
from django.core.management.base import BaseCommand
from django.conf import settings

from clinic import services
from clinic import logger as log


class Command(BaseCommand):
    help = 'Фоновая синхронизация блокчейна с пирами (автовосстановление)'

    def handle(self, *args, **options):
        self.stdout.write(self.style.SUCCESS(f"[{settings.NODE_ID}] Запуск фоновой синхронизации..."))
        sync_interval = getattr(settings, 'SYNC_INTERVAL', 10)  # Проверка каждые 10 секунд
        
        while True:
            time.sleep(sync_interval)
            try:
                local_h = services.local_height()
                
                for peer in getattr(settings, 'PEERS', []):
                    try:
                        # 1. Запрашиваем высоту пира
                        resp = requests.get(
                            f"{peer.rstrip('/')}/clinic/network/height",
                            headers={"X-Internal-Token": settings.INTERNAL_SYNC_TOKEN},
                            timeout=3
                        )
                        
                        if resp.status_code == 200:
                            peer_data = resp.json()
                            peer_h = peer_data.get("height", -1)
                            
                            # 2. Если пир впереди, забираем недостающие блоки
                            if peer_h > local_h:
                                self.stdout.write(
                                    self.style.WARNING(
                                        f"[{settings.NODE_ID}] Обнаружено отставание! Локально: {local_h}, Пир ({peer}): {peer_h}. Начинаю синхронизацию..."
                                    )
                                )
                                log.log_sync('receive', peer=peer, data_type='chain', details={
                                    'local_h': local_h, 
                                    'peer_h': peer_h
                                })
                                
                                blocks_resp = requests.get(
                                    f"{peer.rstrip('/')}/clinic/network/blocks?from={local_h + 1}",
                                    headers={"X-Internal-Token": settings.INTERNAL_SYNC_TOKEN},
                                    timeout=5
                                )
                                
                                if blocks_resp.status_code == 200:
                                    blocks_data = blocks_resp.json().get("blocks", [])
                                    for b_data in blocks_data:
                                        ok, err = services.validate_incoming_block(b_data)
                                        if ok:
                                            services.add_block_from_dict(b_data)
                                            log.log_sync('receive', peer=peer, data_type='block', success=True, details={
                                                'index': b_data['index']
                                            })
                                            self.stdout.write(f"  + Добавлен блок #{b_data['index']}")
                                        else:
                                            log.log_sync('receive', peer=peer, data_type='block', success=False, details={
                                                'index': b_data['index'], 
                                                'error': err
                                            })
                                    
                                    # Обновляем локальную высоту после пакета
                                    local_h = services.local_height()
                                    
                    except requests.exceptions.RequestException:
                        # Пир недоступен, это нормально в распределенной сети, просто идем дальше
                        pass
                        
            except Exception as e:
                log.log_system(f"Критическая ошибка в фоновой синхронизации: {e}", level='error')