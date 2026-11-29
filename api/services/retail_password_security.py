"""Independent RayNoor public customer login-session protection."""
import hmac
from django.conf import settings
from django.utils.crypto import salted_hmac

SESSION_ACCOUNT_KEY = 'raynoor_retail_account'
SESSION_STAMP_KEY = 'raynoor_retail_auth_stamp'

def _stamp(account):
    return salted_hmac(
        'raynoor.retail.login.session.v1',
        f'{account.pk}:{account.password_hash}',
        secret=settings.SECRET_KEY,
    ).hexdigest()

def start_session(request, account):
    request.session.cycle_key()
    request.session[SESSION_ACCOUNT_KEY] = account.pk
    request.session[SESSION_STAMP_KEY] = _stamp(account)

def get_account(request):
    from api.models.online_shop import OnlineRetailAccount
    pk = request.session.get(SESSION_ACCOUNT_KEY)
    if not pk:
        return None
    account = OnlineRetailAccount.objects.filter(pk=pk).first()
    stamp = request.session.get(SESSION_STAMP_KEY)
    if not account or not stamp or not hmac.compare_digest(stamp, _stamp(account)):
        request.session.pop(SESSION_ACCOUNT_KEY, None)
        request.session.pop(SESSION_STAMP_KEY, None)
        return None
    return account
