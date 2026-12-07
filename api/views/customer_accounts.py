"""Retail-only account management; never authenticates a Django staff user."""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from io import BytesIO
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen
from urllib.error import URLError

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.password_validation import validate_password
from django.core import signing
from django.core.exceptions import ValidationError
from django.core.mail import EmailMessage, get_connection
from django.core.validators import validate_email
from django.db import IntegrityError, transaction
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, resolve, Resolver404
from django.utils.crypto import salted_hmac
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST, require_http_methods

from api.models.online_shop import (OnlineRetailAccount, OnlineSavedAddress, OnlineInvoiceAccess,
    OnlineOrder, OnlineOffer, OnlineDeliveryZone, OnlineRetailPasswordReset)
from api.models.egg_pos import EggPOSSale
from api.services.retail_password_security import get_account, start_session
from api.services.online_shop import free_available
from api.services.invoice_sharing import invoice_data, render_invoice_pdf
from api.views.online_shop import _context, _clean_phone, _limit


def safe_customer_next(value):
    """Return only public shopping routes, never an external or private URL."""
    if not isinstance(value, str) or len(value) > 500 or not value.startswith('/') or value.startswith('//') or '\\' in value or any(ord(c) < 32 for c in value):
        return ''
    try:
        parts = urlsplit(value)
        if parts.scheme or parts.netloc:
            return ''
        match = resolve(parts.path)
        if match.url_name in {'raynoor_store', 'raynoor_cart', 'raynoor_checkout', 'raynoor_product_detail'}:
            return reverse(match.url_name, kwargs=match.kwargs)
    except (Resolver404, ValueError):
        pass
    return ''


def google_config():
    return (os.environ.get('RAYNOOR_GOOGLE_CLIENT_ID', ''),
            os.environ.get('RAYNOOR_GOOGLE_CLIENT_SECRET', ''),
            os.environ.get('RAYNOOR_GOOGLE_REDIRECT_URI', 'https://raynoororganics.com/api/shop/google/callback/'))


def email_enabled():
    return os.environ.get('RAYNOOR_CUSTOMER_EMAIL_ENABLED', '0') == '1'


def public_url(name, args=()):
    base = getattr(settings, 'RAYNOOR_PUBLIC_SITE_URL', 'https://raynoororganics.com') or 'https://raynoororganics.com'
    return base.rstrip('/') + reverse(name, args=args)


def private(response):
    response['Cache-Control'] = 'private, no-store, max-age=0'
    response['Referrer-Policy'] = 'same-origin'
    response['X-Robots-Tag'] = 'noindex, nofollow, noarchive'
    return response


def page(request, template, **kwargs):
    return private(render(request, 'api/' + template, {**_context(request),
        'google_enabled': all(google_config()), 'email_enabled': email_enabled(),
        'support_number': (os.environ.get('RAYNOOR_SUPPORT_WHATSAPP', '') if re.fullmatch(r'[1-9][0-9]{7,14}', os.environ.get('RAYNOOR_SUPPORT_WHATSAPP', '')) else ''), **kwargs}))


def normalize_email(raw):
    value = (raw or '').strip().lower()
    validate_email(value)
    if len(value) > 254:
        raise ValidationError('Email address is too long.')
    return value


def stamp(account):
    return salted_hmac('raynoor.customer.email.v1', f'{account.pk}:{account.password_hash}:{account.email}:{account.verified_email}').hexdigest()


def make_token(account, purpose):
    return signing.dumps({'id': account.pk, 'stamp': stamp(account)}, salt='raynoor.customer.' + purpose)


def token_account(token, purpose, lock=False):
    try:
        if len(token) > 1024:
            return None
        payload = signing.loads(token, salt='raynoor.customer.' + purpose, max_age=1800 if purpose == 'reset' else 86400)
        rows = OnlineRetailAccount.objects.select_for_update() if lock else OnlineRetailAccount.objects
        account = rows.filter(pk=payload['id']).first()
        if account and hmac.compare_digest(payload['stamp'], stamp(account)):
            return account
    except (signing.BadSignature, KeyError, TypeError, ValueError):
        pass
    return None


def send_account_email(account, purpose):
    if not email_enabled():
        return False
    recipient = account.verified_email if purpose == 'reset' else account.email
    if not recipient:
        return False
    link = public_url('raynoor_email_reset' if purpose == 'reset' else 'raynoor_verify_email', [make_token(account, purpose)])
    subject = 'Reset your RayNoor password' if purpose == 'reset' else 'Verify your RayNoor email'
    try:
        connection = get_connection(backend='django.core.mail.backends.smtp.EmailBackend',
            host=os.environ.get('EMAIL_HOST', 'localhost'), port=int(os.environ.get('EMAIL_PORT', '587')),
            username=os.environ.get('EMAIL_HOST_USER', ''), password=os.environ.get('EMAIL_HOST_PASSWORD', ''),
            use_tls=os.environ.get('EMAIL_USE_TLS', '1') == '1', use_ssl=os.environ.get('EMAIL_USE_SSL', '0') == '1', timeout=8)
        return bool(EmailMessage(subject, f'Hello,\n\n{subject}:\n{link}\n\nThis link expires in {"30 minutes" if purpose == "reset" else "24 hours"}. If you did not request it, ignore this email.\nRayNoor Organic Farms',
            os.environ.get('DEFAULT_FROM_EMAIL', 'RayNoor <no-reply@raynoororganics.com>'), [recipient], connection=connection).send())
    except Exception:
        # Never expose mail credentials, address, or reset token in errors/logs.
        return False


@never_cache
@require_POST
def google_start(request):
    client_id, secret, callback = google_config()
    if not all((client_id, secret, callback)):
        messages.info(request, 'Google sign-in is not configured yet. Use your mobile number or email.')
        return redirect('raynoor_retail_login')
    try:
        _limit(request, 'google-start', 20, 3600)
    except ValueError as e:
        messages.error(request, str(e)); return redirect('raynoor_retail_login')
    account = get_account(request)
    if account and request.POST.get('link') != '1':
        return redirect('raynoor_account')
    if account and not check_password(request.POST.get('password', ''), account.password_hash):
        messages.error(request, 'Confirm your current password before connecting Google.')
        return redirect('raynoor_account')
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
    request.session['rn_google_flow'] = {'state': state, 'verifier': verifier, 'time': int(time.time()), 'link_id': account.pk if account else None, 'next': safe_customer_next(request.POST.get('next'))}
    request.session.pop('rn_google_pending', None)
    return redirect('https://accounts.google.com/o/oauth2/v2/auth?' + urlencode({
        'client_id': client_id, 'redirect_uri': callback, 'response_type': 'code', 'scope': 'openid email profile',
        'state': state, 'code_challenge': challenge, 'code_challenge_method': 'S256', 'prompt': 'select_account'}))


def google_identity(code, verifier):
    """Exchange the one-time code, then fetch Google's TLS-protected UserInfo.
    Access/refresh tokens are not persisted. Fixed Google endpoints only.
    """
    client_id, secret, callback = google_config()
    body = urlencode({'code': code, 'client_id': client_id, 'client_secret': secret,
        'redirect_uri': callback, 'grant_type': 'authorization_code', 'code_verifier': verifier}).encode()
    with urlopen(Request('https://oauth2.googleapis.com/token', data=body, headers={'Content-Type': 'application/x-www-form-urlencoded'}), timeout=8) as res:
        access = json.loads(res.read(65536))['access_token']
    with urlopen(Request('https://openidconnect.googleapis.com/v1/userinfo', headers={'Authorization': 'Bearer ' + access}), timeout=8) as res:
        info = json.loads(res.read(65536))
    sub = info.get('sub')
    if not isinstance(sub, str) or not 1 <= len(sub) <= 255 or info.get('email_verified') is not True:
        raise ValueError('Unverified Google identity')
    email = normalize_email(info.get('email'))
    return {'sub': sub, 'email': email, 'name': str(info.get('name') or 'RayNoor customer')[:120],
            'email_authoritative': email.endswith('@gmail.com') or bool(info.get('hd')), 'time': int(time.time())}


@never_cache
@require_GET
def google_callback(request):
    flow = request.session.pop('rn_google_flow', None)
    state = request.GET.get('state', '')
    code = request.GET.get('code', '')
    if not flow or not code or len(code) > 4096 or not hmac.compare_digest(flow['state'], state) or time.time() - flow['time'] > 600 or not all(google_config()):
        messages.error(request, 'Google sign-in expired or was cancelled. Please try again.')
        return redirect('raynoor_retail_login')
    account = get_account(request)
    if (account.pk if account else None) != flow['link_id']:
        messages.error(request, 'Your account session changed. Please start again.')
        return redirect('raynoor_retail_login')
    try:
        info = google_identity(code, flow['verifier'])
        known = OnlineRetailAccount.objects.filter(google_subject=info['sub']).first()
        if account:
            if (known and known.pk != account.pk) or (account.google_subject and account.google_subject != info['sub']):
                raise ValueError('This Google account cannot be connected.')
            with transaction.atomic():
                locked = OnlineRetailAccount.objects.select_for_update().get(pk=account.pk)
                if locked.password_hash != account.password_hash or (locked.google_subject and locked.google_subject != info['sub']):
                    raise ValueError('Account changed. Please try again.')
                locked.google_subject = info['sub']; locked.save(update_fields=['google_subject'])
            messages.success(request, 'Google sign-in connected.'); return redirect('raynoor_account')
        if known:
            start_session(request, known, remember=True)
            return redirect(safe_customer_next(flow.get('next')) or reverse('raynoor_account'))
        if OnlineRetailAccount.objects.filter(verified_email=info['email']).exists():
            messages.info(request, 'Sign in to your existing RayNoor account first, then connect Google from My Account.')
            return redirect('raynoor_retail_login')
        # A new Google identity gets a shopping account immediately, without a
        # placeholder phone. Never claim an existing account by matching email.
        # Google is authoritative for Gmail and hosted Workspace addresses.
        authoritative = info.get('email_authoritative', info['email'].endswith('@gmail.com'))
        with transaction.atomic():
            account = OnlineRetailAccount.objects.create(
                name=(info['name'].strip() or 'RayNoor customer')[:120], phone=None,
                email=info['email'], verified_email=info['email'] if authoritative else None,
                google_subject=info['sub'], password_hash=make_password(None))
        start_session(request, account, remember=True)
        messages.success(request, 'Welcome to RayNoor! Add your mobile number when you check out.')
        target = safe_customer_next(flow.get('next')) or reverse('raynoor_cart' if request.session.get('raynoor_cart') else 'raynoor_store')
        return redirect(target)
    except (URLError, OSError, ValueError, KeyError, TypeError, ValidationError, IntegrityError):
        messages.error(request, 'Google sign-in could not be completed. Please try again or use your existing account.')
        return redirect('raynoor_retail_login')


@never_cache
@require_http_methods(['GET', 'POST'])
def google_complete(request):
    # Retain old URL for bookmarks/in-flight browser tabs. New Google callbacks
    # no longer use a completion form; restart old pending flows safely.
    request.session.pop('rn_google_pending', None)
    return redirect('raynoor_account' if get_account(request) else 'raynoor_retail_login')


@never_cache
@require_http_methods(['GET', 'POST'])
def account_profile(request):
    account = get_account(request)
    if not account:
        return redirect('raynoor_retail_login')
    if request.method == 'POST':
        action = request.POST.get('action')
        try:
            _limit(request, 'account-profile', 30, 3600)
            if action == 'profile':
                name = (request.POST.get('name') or '').strip()
                if not 2 <= len(name) <= 120:
                    raise ValueError('Enter your full name.')
                account.name = name; account.save(update_fields=['name'])
            elif action == 'email':
                email = normalize_email(request.POST.get('email'))
                if not email_enabled():
                    raise ValueError('Email verification is not configured yet.')
                # Password-backed accounts must reauthenticate; Google-only users may verify the email returned by Google only.
                if not check_password(request.POST.get('password', ''), account.password_hash):
                    if not (account.google_subject and not account.verified_email and account.email == email and account.password_hash.startswith('!')):
                        raise ValueError('Confirm your current password before changing email.')
                _limit(request, 'verify-send', 5, 3600)
                # Keep the old verified email for login/recovery until new one is proven.
                account.email = email; account.save(update_fields=['email'])
                if not send_account_email(account, 'verify'):
                    raise ValueError('Email could not be sent. Please try again later.')
                messages.success(request, 'Verification email sent. Open it while signed in to this account.')
                return redirect('raynoor_profile')
            elif action == 'password':
                if not check_password(request.POST.get('current_password', ''), account.password_hash):
                    raise ValueError('Incorrect current password. Use verified email recovery if needed.')
                password = request.POST.get('password', '')
                if password != request.POST.get('confirmation'):
                    raise ValueError('Passwords do not match.')
                validate_password(password)
                account.password_hash = make_password(password); account.save(update_fields=['password_hash'])
                start_session(request, account)
            elif action == 'address':
                label = (request.POST.get('label') or '').strip()
                address = (request.POST.get('address') or '').strip()
                zone = OnlineDeliveryZone.objects.filter(pk=request.POST.get('zone') or 0, is_active=True).first()
                if not zone or not 1 <= len(label) <= 40 or not 10 <= len(address) <= 500:
                    raise ValueError('Enter a label, full address and active delivery area.')
                with transaction.atomic():
                    OnlineRetailAccount.objects.select_for_update().get(pk=account.pk)
                    if request.POST.get('address_id'):
                        saved = get_object_or_404(OnlineSavedAddress, pk=request.POST['address_id'], account=account)
                        saved.label, saved.address, saved.zone = label, address, zone; saved.save()
                    else:
                        if account.addresses.count() >= 10:
                            raise ValueError('Remove an old address before adding another.')
                        OnlineSavedAddress.objects.create(account=account, label=label, address=address, zone=zone)
            elif action == 'delete_address':
                get_object_or_404(OnlineSavedAddress, pk=request.POST.get('address_id'), account=account).delete()
            else:
                raise ValueError('Unknown account action.')
            messages.success(request, 'Your account has been updated.')
        except (ValidationError, ValueError, IntegrityError) as e:
            messages.error(request, ' '.join(e.messages) if isinstance(e, ValidationError) else ('Could not save these details.' if isinstance(e, IntegrityError) else str(e)))
        return redirect('raynoor_profile')
    return page(request, 'online_account_profile.html', addresses=account.addresses.select_related('zone'), zones=OnlineDeliveryZone.objects.filter(is_active=True))


@never_cache
@require_http_methods(['GET', 'POST'])
def verify_email(request, token):
    account = token_account(token, 'verify')
    current = get_account(request)
    valid = bool(account and current and account.pk == current.pk and account.email)
    if request.method == 'POST' and valid:
        try:
            with transaction.atomic():
                locked = token_account(token, 'verify', lock=True)
                if not locked or locked.pk != current.pk:
                    raise ValueError('Verification expired.')
                locked.verified_email = normalize_email(locked.email); locked.save(update_fields=['verified_email'])
            messages.success(request, 'Email verified. You can now sign in or recover your password using email.')
            return redirect('raynoor_profile')
        except (IntegrityError, ValueError, ValidationError):
            messages.error(request, 'This email could not be verified for this account.')
    return page(request, 'online_email_token.html', valid=valid, verify=True)


@never_cache
@require_http_methods(['GET', 'POST'])
def email_reset_request(request):
    sent = request.method == 'POST'
    if sent and email_enabled():
        try:
            _limit(request, 'email-reset', 5, 3600)
            email = normalize_email(request.POST.get('email'))
            account = OnlineRetailAccount.objects.filter(verified_email=email).first()
            if account:
                send_account_email(account, 'reset')
        except (ValueError, ValidationError):
            pass
    return page(request, 'online_email_forgot.html', sent=sent)


@never_cache
@require_http_methods(['GET', 'POST'])
def email_reset(request, token):
    account = token_account(token, 'reset')
    valid = bool(account and account.verified_email)
    if request.method == 'POST' and valid:
        try:
            _limit(request, 'email-reset-confirm', 10, 3600)
            password = request.POST.get('password', '')
            if password != request.POST.get('confirmation'):
                raise ValueError('Passwords do not match.')
            validate_password(password)
            with transaction.atomic():
                locked = token_account(token, 'reset', lock=True)
                if not locked or not locked.verified_email:
                    raise ValueError('This reset link has expired.')
                locked.password_hash = make_password(password); locked.save(update_fields=['password_hash'])
                OnlineRetailPasswordReset.objects.filter(account=locked, status__in=['issued', 'pending']).update(status='revoked', token_hash='')
            request.session.pop('raynoor_retail_account', None)
            request.session.pop('raynoor_retail_auth_stamp', None)
            messages.success(request, 'Password updated. Please sign in again.')
            return redirect('raynoor_retail_login')
        except (ValidationError, ValueError) as e:
            messages.error(request, ' '.join(e.messages) if isinstance(e, ValidationError) else str(e))
    return page(request, 'online_email_token.html', valid=valid, verify=False)


@never_cache
@require_GET
def account_invoice(request, sale_id):
    account = get_account(request)
    if not account:
        return redirect('raynoor_retail_login')
    from django.db.models import Q
    sale = get_object_or_404(EggPOSSale.objects.filter(is_reversed=False).filter(
        Q(online_order__account=account, online_order__status=OnlineOrder.DELIVERED) |
        Q(onlineinvoiceaccess__account=account)).exclude(online_order__account__isnull=False, online_order__account__in=OnlineRetailAccount.objects.exclude(pk=account.pk)), pk=sale_id)
    data = invoice_data(sale); data['phone'] = ''
    if request.GET.get('format') == 'pdf':
        return private(FileResponse(BytesIO(render_invoice_pdf(data)), as_attachment=True, filename=data['filename'], content_type='application/pdf'))
    # Existing customer invoice template uses a ?format=pdf link; no public bearer token is issued.
    return private(render(request, 'api/customer_invoice.html', {'invoice': data, 'account_invoice': True}))


@never_cache
@require_POST
def reorder(request, order_id):
    account = get_account(request)
    if not account:
        return redirect('raynoor_retail_login')
    order = get_object_or_404(OnlineOrder, pk=order_id, account=account)
    cart = dict(request.session.get('raynoor_cart', {})); added = skipped = 0
    for item in order.items.select_related('offer', 'product'):
        offer = item.offer
        if not offer.is_active or not offer.product.is_active or offer.product_id != item.product_id or offer.pack_size != item.pack_size:
            skipped += 1; continue
        key = str(offer.pk); amount = int(cart.get(key, 0)) + item.pack_count
        if amount > 24 or (not offer.prebooking_enabled and amount * offer.pack_size > free_available(offer.product_id)) or (key not in cart and len(cart) >= 20) or sum(int(x) for x in cart.values()) + item.pack_count > 60:
            skipped += 1; continue
        cart[key] = amount; added += 1
    request.session['raynoor_cart'] = cart
    messages.info(request, f'{added} product(s) added at current prices; {skipped} unavailable or over the cart limit. Review your cart before checkout.')
    return redirect('raynoor_cart')


@never_cache
@require_http_methods(['GET', 'POST'])
def approve_invoice(request):
    """Owner-only explicit sale-by-sale grants. No bulk phone-based linking."""
    if not request.user.is_authenticated or not request.user.is_active or not request.user.is_superuser:
        raise Http404
    if request.method == 'POST':
        try:
            if not request.user.check_password(request.POST.get('password', '')):
                raise ValueError('Administrator password incorrect.')
            if request.POST.get('action') == 'revoke':
                get_object_or_404(OnlineInvoiceAccess, pk=request.POST.get('grant_id')).delete()
                messages.success(request, 'Invoice access revoked.')
            else:
                if request.POST.get('verified') != 'yes':
                    raise ValueError('Independently verify the customer and invoice ownership before granting access.')
                account = OnlineRetailAccount.objects.get(phone=_clean_phone(request.POST.get('phone')))
                sale = EggPOSSale.objects.get(sale_number=(request.POST.get('invoice') or '').strip().upper(), is_reversed=False)
                if OnlineOrder.objects.filter(pos_sale=sale, account__isnull=False).exclude(account=account).exists():
                    raise ValueError('This invoice already belongs to a different online account.')
                if _clean_phone(sale.customer_phone or (sale.customer.phone if sale.customer else '')) != account.phone:
                    raise ValueError('Invoice phone does not match. Resolve the original record with the customer first.')
                OnlineInvoiceAccess.objects.create(account=account, sale=sale, approved_by=request.user)
                messages.success(request, 'Invoice access granted to the verified customer account.')
        except (OnlineRetailAccount.DoesNotExist, EggPOSSale.DoesNotExist, IntegrityError, ValueError) as e:
            messages.error(request, str(e) if isinstance(e, ValueError) else 'Account or invoice unavailable, or already linked.')
        return redirect('raynoor_invoice_access_admin')
    return private(render(request, 'api/online_invoice_access_admin.html', {'grants': OnlineInvoiceAccess.objects.select_related('account', 'sale', 'approved_by').order_by('-approved_at')[:100]}))
