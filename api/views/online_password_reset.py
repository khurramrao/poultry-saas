"""Secure staff-assisted password recovery for RayNoor's phone-only retail accounts.

No password reset from knowing a telephone number alone; only a superuser who
has independently verified the customer can send the one-time WhatsApp link.
"""
import hashlib
import hmac
import secrets
from datetime import timedelta
from urllib.parse import quote
from django.conf import settings

from django.contrib import messages
from django.contrib.auth.hashers import make_password
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from api.models.online_shop import OnlineRetailAccount, OnlineRetailPasswordReset
from api.views.online_shop import _clean_phone, _context, _limit

RESET_MINUTES = 30


def _private(response):
    response['Cache-Control'] = 'private, no-store, max-age=0'
    response['Referrer-Policy'] = 'no-referrer'
    response['X-Robots-Tag'] = 'noindex, nofollow, noarchive'
    return response


@never_cache
@require_http_methods(['GET', 'POST'])
def request_reset(request):
    requested = False
    if request.method == 'POST':
        try:
            _limit(request, 'retail-password-recovery', 5, 3600)
            phone = _clean_phone(request.POST.get('phone'))
        except ValueError:
            phone = None
        if phone:
            account = OnlineRetailAccount.objects.filter(phone=phone).first()
            if account:
                # Avoid duplicate requests, email/phone enumeration and alert floods.
                recent = timezone.now() - timedelta(minutes=30)
                pending = OnlineRetailPasswordReset.objects.filter(
                    account=account, status=OnlineRetailPasswordReset.PENDING,
                    created_at__gte=recent,
                ).exists()
                if not pending:
                    OnlineRetailPasswordReset.objects.create(account=account)
        requested = True
    return _private(render(request, 'api/online_password_forgot.html', {
        **_context(request), 'requested': requested,
    }))


@never_cache
@require_http_methods(['GET', 'POST'])
def admin_requests(request):
    if not request.user.is_authenticated or not request.user.is_active or not request.user.is_superuser:
        raise Http404('Not found')

    whats_app_url = None
    if request.method == 'POST':
        try:
            rid = int(request.POST.get('reset_id') or '0')
        except ValueError:
            rid = 0
        if request.POST.get('verified_customer') != 'yes':
            messages.error(request, 'Verify the customer before issuing a password reset link.')
        elif not request.user.check_password(request.POST.get('admin_password') or ''):
            messages.error(request, 'Administrator password is incorrect.')
        else:
            with transaction.atomic():
                record = (OnlineRetailPasswordReset.objects.select_for_update()
                          .select_related('account').filter(
                              pk=rid, status=OnlineRetailPasswordReset.PENDING,
                              created_at__gte=timezone.now() - timedelta(days=2),
                          ).first())
                if not record:
                    messages.error(request, 'Reset request is no longer pending. Refresh the list.')
                else:
                    # Make all prior links unusable for this account.
                    OnlineRetailPasswordReset.objects.filter(
                        account=record.account, status=OnlineRetailPasswordReset.ISSUED,
                    ).update(status=OnlineRetailPasswordReset.REVOKED, token_hash='')
                    raw_token = secrets.token_urlsafe(32)
                    record.token_hash = hashlib.sha256(raw_token.encode('ascii')).hexdigest()
                    record.status = OnlineRetailPasswordReset.ISSUED
                    record.issued_at = timezone.now()
                    record.expires_at = record.issued_at + timedelta(minutes=RESET_MINUTES)
                    record.verified_by = request.user
                    record.save(update_fields=['token_hash', 'status', 'issued_at', 'expires_at', 'verified_by'])
                    # Never derive a customer password-reset destination from an arbitrary Host header.
                    public_site = getattr(settings, 'RAYNOOR_PUBLIC_SITE_URL', None)
                    if not public_site:
                        # Local testing may use the local site; production uses a fixed domain.
                        host = request.get_host()
                        public_site = ('http://' + host) if (settings.DEBUG and host in {
                            '127.0.0.1:8000', 'localhost:8000',
                        }) else 'https://raynoororganics.com'
                    reset_link = public_site.rstrip('/') + reverse(
                        'raynoor_retail_reset_password', args=[record.pk, raw_token],
                    )
                    phone = record.account.phone
                    whatsapp_phone = '92' + phone[1:]
                    content = ('Assalam-o-Alaikum. This is your RayNoor Organic Farms customer-account '
                               'password reset link: ' + reset_link + '\n\n'
                               'The link expires in 30 minutes and can be used once. '
                               'If you did not request this, please ignore this message.')
                    whats_app_url = 'https://wa.me/' + whatsapp_phone + '?text=' + quote(content)
                    messages.success(request, 'Link prepared. Open WhatsApp and send it to the registered number.')

    rows = OnlineRetailPasswordReset.objects.select_related('account').filter(
        status=OnlineRetailPasswordReset.PENDING,
        created_at__gte=timezone.now() - timedelta(days=2),
    ).order_by('created_at')[:100]
    return _private(render(request, 'api/online_password_admin.html', {
        'requests': rows, 'whatsapp_url': whats_app_url,
    }))


@never_cache
@require_http_methods(['GET', 'POST'])
def reset_password(request, reset_id, token):
    if len(token) > 128 or len(token) < 32:
        raise Http404('Reset link is invalid')
    token_hash = hashlib.sha256(token.encode('utf-8')).hexdigest()
    record = OnlineRetailPasswordReset.objects.select_related('account').filter(pk=reset_id).first()

    def token_valid(current):
        return bool(current and current.status == OnlineRetailPasswordReset.ISSUED
                    and current.expires_at and timezone.now() < current.expires_at
                    and current.token_hash and hmac.compare_digest(current.token_hash, token_hash))

    if not token_valid(record):
        return _private(render(request, 'api/online_password_reset.html', {
            'invalid': True,
        }, status=400))

    if request.method == 'POST':
        new_password = request.POST.get('password') or ''
        confirmation = request.POST.get('confirm_password') or ''
        if new_password != confirmation:
            messages.error(request, 'The two passwords do not match.')
        else:
            try:
                validate_password(new_password)
            except ValidationError as e:
                messages.error(request, ' '.join(e.messages))
            else:
                with transaction.atomic():
                    locked = (OnlineRetailPasswordReset.objects.select_for_update()
                              .select_related('account').filter(pk=reset_id).first())
                    if not token_valid(locked):
                        return _private(render(request, 'api/online_password_reset.html', {'invalid': True}, status=400))
                    account = locked.account
                    account.password_hash = make_password(new_password)
                    account.save(update_fields=['password_hash'])
                    OnlineRetailPasswordReset.objects.filter(
                        account=account, status__in=[OnlineRetailPasswordReset.ISSUED, OnlineRetailPasswordReset.PENDING],
                    ).update(status=OnlineRetailPasswordReset.REVOKED, token_hash='')
                    locked.status = OnlineRetailPasswordReset.USED
                    locked.used_at = timezone.now()
                    locked.token_hash = ''
                    locked.save(update_fields=['status', 'used_at', 'token_hash'])
                messages.success(request, 'Password changed successfully. Please sign in with your new password.')
                return redirect('raynoor_retail_login')
    return _private(render(request, 'api/online_password_reset.html', {'invalid': False}))
