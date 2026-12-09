from django.conf import settings

def debug_mode(request):
    """Делает переменную debug доступной во всех шаблонах."""
    return {'debug': settings.DEBUG}