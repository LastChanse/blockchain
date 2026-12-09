from django.contrib.auth import user_logged_in, user_logged_out
from django.dispatch import receiver
from . import logger as log

@receiver(user_logged_in)
def on_login(sender, request, user, **kwargs):
    log.log_auth('login', username=user.username, success=True, details={
        'ip': request.META.get('REMOTE_ADDR'),
    })

@receiver(user_logged_out)
def on_logout(sender, request, user, **kwargs):
    log.log_auth('logout', username=user.username if user else 'anonymous', success=True)