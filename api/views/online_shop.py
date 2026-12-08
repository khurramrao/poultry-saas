"""Public RayNoor Lahore shop + separate admin-only fulfillment dashboard."""
from api.models.egg_pos import RetailProductCategory
import re
import uuid
from datetime import date, timedelta
from django.views.decorators.cache import never_cache
from decimal import Decimal
from django.contrib import messages
from django.contrib.auth.hashers import make_password, check_password
from django.contrib.auth.password_validation import validate_password
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.core.exceptions import ValidationError
from django.http import Http404, HttpResponse
from django.shortcuts import render, redirect, get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST, require_http_methods, require_GET
from api.models.online_shop import OnlineRetailAccount, OnlineOffer, OnlineOfferGalleryPhoto, OnlineDeliveryZone, OnlineOrder
from api.services.retail_password_security import get_account as _secure_retail_account, start_session as _start_retail_session
from api.forms_online_shop import OnlineOfferSetupForm, OnlineDeliveryZoneSetupForm
from api.services.online_offer_images import prepare_offer_photo
from api.models.egg_pos import EggPOSProduct
from api.models.egg_pos_prebooking import (
    EggPOSManualPrebooking, EggPOSManualPrebookingLine, EggPOSManualPrebookingEvent,
)
from api.services.online_shop import checkout_order, action_order, free_available, cash
from api.services.online_combined_cart import inspect_cart
from api.services.aggregate_traffic import measure_page, count_event
from api.services import meta_pixel, meta_capi
from api.services.flash_sales import catalogue, cart_preview


PHONE = re.compile(r'^03\d{9}$')


def _account(request):
    return _secure_retail_account(request)


def _context(request):
    cart = request.session.get('raynoor_cart', {})
    account = _account(request)
    context = {'account': account, 'cart_count': sum(int(n) for n in cart.values())}
    if request.resolver_match and request.resolver_match.url_name in {'raynoor_store', 'raynoor_cart', 'raynoor_checkout', 'raynoor_product_detail'}:
        context['shopping_return'] = request.path
    if account and request.resolver_match and request.resolver_match.url_name == 'raynoor_checkout':
        context['saved_addresses'] = account.addresses.filter(zone__is_active=True).select_related('zone')
    return context


def _clean_phone(raw):
    value = re.sub(r'[\s\-()]', '', raw or '')
    if value.startswith('+92'):
        value = '0' + value[3:]
    if value.startswith('92'):
        value = '0' + value[2:]
    if not PHONE.fullmatch(value):
        raise ValueError('Enter a valid Pakistani mobile number (03XXXXXXXXX).')
    return value


def _limit(request, category, limit, window=3600):
    remote = (request.META.get('REMOTE_ADDR') or 'unknown')[:64]
    key = f'raynoor:{category}:{remote}'
    count = cache.get(key, 0)
    if count >= limit:
        raise ValueError('Too many attempts. Please try again later.')
    cache.set(key, count+1, window)


@require_GET
def offer_photo(request, offer_id):
    """Serve sanitized photo bytes from DB; unpublished offers visible only to shop admins."""
    offer = get_object_or_404(OnlineOffer.objects.select_related('product'), pk=offer_id)
    public = offer.is_active and offer.product.is_active
    if not public and not _can_manage_shop_settings(request.user):
        raise Http404('Photo not found')
    if not offer.photo_mime or not offer.photo_data:
        raise Http404('Photo not found')
    response = HttpResponse(bytes(offer.photo_data), content_type='image/jpeg')
    response['X-Content-Type-Options'] = 'nosniff'
    response['Content-Disposition'] = 'inline; filename="raynoor-egg-pack.jpg"'
    response['Cache-Control'] = 'public, max-age=300' if public else 'private, no-store'
    return response


@require_GET
def offer_gallery_photo(request, photo_id):
    photo = get_object_or_404(
        OnlineOfferGalleryPhoto.objects.select_related('offer', 'offer__product'), pk=photo_id
    )
    public = photo.offer.is_active and photo.offer.product.is_active
    if not public and not _can_manage_shop_settings(request.user):
        raise Http404('Photo not found')
    response = HttpResponse(bytes(photo.photo_data), content_type='image/jpeg')
    response['X-Content-Type-Options'] = 'nosniff'
    response['Content-Disposition'] = 'inline; filename="raynoor-gallery.jpg"'
    response['Cache-Control'] = 'public, max-age=300' if public else 'private, no-store'
    return response


@require_GET
@measure_page("product")
def product_detail(request, offer_id):
    """Public retail details; only published POS-backed packs are visible."""
    offer = get_object_or_404(
        OnlineOffer.objects.filter(is_active=True, product__is_active=True)
        .select_related('product').defer('photo_data'),
        pk=offer_id,
    )
    gallery = list(offer.gallery_photos.defer('photo_data'))
    related_offers = list(
        OnlineOffer.objects.filter(product_id=offer.product_id, is_active=True,
                                   product__is_active=True)
        .exclude(pk=offer.pk).select_related('product').defer('photo_data')
        .order_by('pack_size', 'id')[:6]
    )
    stock_packs = min(24, free_available(offer.product_id) // offer.pack_size)
    cart_count = request.session.get('raynoor_cart', {}).get(str(offer.pk), 1)
    sale_row = {'offer':offer, 'stock_packs':stock_packs}
    sale_context = catalogue([sale_row])
    return render(request, 'api/online_product_detail.html', {
        **_context(request), **sale_context, 'flash':sale_row['flash'], 'offer': offer, 'gallery': gallery,
        'related_offers': related_offers, 'stock_packs': stock_packs,
        'selected_packs': cart_count,
        'zones_active': OnlineDeliveryZone.objects.filter(is_active=True).exists(),
    })


@require_http_methods(['GET', 'POST'])
@never_cache
def online_prebooking(request, offer_id):
    """Customer request for a *published, enabled, unavailable pack*.

    No stock reservation, POS sale, inventory deduction or ledger posting.
    Staff must reconfirm in the existing manual pre-booking register.
    """
    offer = get_object_or_404(
        OnlineOffer.objects.select_related('product').filter(
            is_active=True, prebooking_enabled=True, product__is_active=True,
        ).defer('photo_data'), pk=offer_id,
    )
    if free_available(offer.product_id) >= offer.pack_size:
        messages.info(request, 'This pack is now available. Please add it to your cart instead.')
        return redirect('raynoor_product_detail', offer_id=offer.pk)

    initial = {
        'customer_name': '', 'customer_phone': '', 'delivery_area': '',
        'quantity': '1', 'notes': '',
        'request_token': str(uuid.uuid4()),
    }
    if request.method == 'GET':
        account = _account(request)
        if account:
            initial.update(customer_name=account.name, customer_phone=account.phone or '')
        return render(request, 'api/online_prebooking.html', {
            **_context(request), 'offer': offer, 'form': initial, 'error': '',
        })

    data = {key: (request.POST.get(key) or '').strip() for key in initial}
    error = ''
    try:
        if request.POST.get('website'):
            raise ValueError('Could not submit the request. Please try again.')
        name = data['customer_name']
        if not (2 <= len(name) <= 150):
            raise ValueError('Enter your name (2–150 characters).')
        phone = _clean_phone(data['customer_phone'])
        if not (1 <= len(data['delivery_area']) <= 180):
            raise ValueError('Enter your Lahore delivery area (up to 180 characters).')
        if len(data['notes']) > 250:
            raise ValueError('Please keep notes below 250 characters.')
        try:
            qty = int(data['quantity'])
        except (TypeError, ValueError):
            raise ValueError('Choose a valid whole-number quantity.')
        if not 1 <= qty <= 24:
            raise ValueError('Choose between 1 and 24 packs.')
        # Website visitors cannot set delivery dates; staff agrees a schedule by phone.
        try:
            token = uuid.UUID(data['request_token'])
        except (ValueError, TypeError, AttributeError):
            raise ValueError('The form expired. Please reload and submit again.')

        # Secondary database-backed limit prevents repeated public requests
        # even if local-memory cache is reset between Railway workers.
        with transaction.atomic():
            old = EggPOSManualPrebooking.objects.filter(request_token=token).first()
            if old:
                messages.success(request, f'Request {old.booking_number} has already been received. No duplicate was created.')
                return redirect('raynoor_store')
            current_offer = OnlineOffer.objects.select_for_update().select_related('product').get(pk=offer.pk)
            if not current_offer.is_active or not current_offer.prebooking_enabled or not current_offer.product.is_active:
                raise ValueError('This item is no longer accepting pre-bookings.')
            if free_available(current_offer.product_id) >= current_offer.pack_size:
                messages.info(request, 'This pack is available again. Please use Add to Cart.')
                return redirect('raynoor_product_detail', offer_id=offer.pk)
            since = timezone.now() - timedelta(hours=24)
            recent = EggPOSManualPrebooking.objects.filter(
                channel='online', customer_phone=phone, created_at__gte=since,
            )
            if recent.count() >= 4:
                raise ValueError('You have reached today’s request limit. Please contact RayNoor for assistance.')
            active_same_offer = recent.filter(
                status__in=['awaiting_stock', 'contact_customer', 'confirmed'],
                lines__product_id=current_offer.product_id,
                lines__unit={1:'jar', 6:'pack6', 12:'dozen', 30:'tray'}.get(current_offer.pack_size, ''),
            ).exists()
            if active_same_offer:
                raise ValueError('You already have a recent request for this product. RayNoor will contact you.')
            unit = 'jar' if not current_offer.product.is_egg else {6:'pack6', 12:'dozen', 30:'tray'}.get(current_offer.pack_size)
            if not unit:
                raise ValueError('This pack cannot currently be pre-booked.')
            if not (Decimal('0.01') <= current_offer.price_per_pack <= Decimal('99999999.99')):
                raise ValueError('This pack is not accepting priced pre-bookings right now.')
            booking = EggPOSManualPrebooking.objects.create(
                request_token=token, customer_name=name, customer_phone=phone,
                channel='online', delivery_area=data['delivery_area'],
                expected_date=None,
                notes=(f'Online Store offer #{offer.pk}' +
                       (f' · Customer note: {data["notes"]}' if data['notes'] else '')),
                status='awaiting_stock', created_by=None,
            )
            EggPOSManualPrebookingLine.objects.create(
                booking=booking, product=current_offer.product,
                quantity=qty, unit=unit, quoted_unit_price=current_offer.price_per_pack,
            )
            EggPOSManualPrebookingEvent.objects.create(
                booking=booking, action='created', actor=None,
                details=f'Customer submitted via Online Store; offer #{offer.pk}; stock not reserved.',
            )
        messages.success(request, (
            f'Pre-booking request {booking.booking_number} received. '
            'Stock and delivery are not confirmed. Our team will contact you.'
        ))
        return redirect('raynoor_store')
    except ValueError as exc:
        error = str(exc)
    except IntegrityError:
        error = 'We could not save this request. Please try again.'
    if not data['request_token']:
        data['request_token'] = str(uuid.uuid4())
    return render(request, 'api/online_prebooking.html', {
        **_context(request), 'offer': offer, 'form': data, 'error': error,
    }, status=400)


@measure_page("store")
def storefront(request):
    offers = list(OnlineOffer.objects.filter(is_active=True, product__is_active=True)
                  .select_related('product').defer('photo_data').order_by('sort_order', 'id'))
    products = []
    for offer in offers:
        available = free_available(offer.product_id)
        products.append({'offer': offer, 'stock_packs': min(24, available // offer.pack_size)})
    sale_context = catalogue(products)
    return render(request, 'api/online_storefront.html', {
        **_context(request), **sale_context, 'products': products,
        'categories': [(key, label) for key, label in RetailProductCategory.options()
                       if any(r['offer'].product.category == key for r in products)],
        'zones_active': OnlineDeliveryZone.objects.filter(is_active=True).exists(),
    })


@require_POST
def cart_change(request):
    cart = dict(request.session.get('raynoor_cart', {}))
    if request.POST.get('clear_cart') == '1':
        request.session['raynoor_cart'] = {}
        request.session.pop('rn_cart_event', None)
        request.session.pop('rn_meta_cart_event', None)
        return redirect('raynoor_cart')
    try:
        offer_id = int(request.POST.get('offer_id', ''))
        amount = int(request.POST.get('count', '1'))
        if not 0 <= amount <= 24:
            raise ValueError('Choose between 0 and 24 packs.')
        if amount == 0:
            cart.pop(str(offer_id), None)
            request.session['raynoor_cart'] = cart
            request.session.pop('rn_cart_event', None)
            request.session.pop('rn_meta_cart_event', None)
            return redirect('raynoor_cart')
        offer = OnlineOffer.objects.filter(pk=offer_id, is_active=True,
                                           product__is_active=True).select_related('product').first()
        if not offer:
            raise ValueError('This product is no longer available.')
        if amount and not offer.prebooking_enabled and amount * offer.pack_size > free_available(offer.product_id):
            raise ValueError('The requested quantity exceeds stock. Pre-booking is not open for this item.')
        previous = int(cart.get(str(offer_id), 0))
        if amount:
            cart[str(offer_id)] = amount
        else:
            cart.pop(str(offer_id), None)
        if len(cart) > 20 or sum(int(x) for x in cart.values()) > 60:
            raise ValueError('Please contact us for bulk orders.')
        request.session['raynoor_cart'] = cart
        if amount > previous:
            count_event(request, 'cart_add', offer_id)
        if amount > previous and request.COOKIES.get('rn_analytics_consent') == 'yes' and not request.user.is_staff and not request.user.is_superuser:
            from api.services.website_analytics import item_payload
            request.session['rn_cart_event'] = item_payload(offer, amount - previous)
        if amount > previous and meta_pixel.allowed(request):
            from api.services.website_analytics import item_payload
            request.session['rn_meta_cart_event'] = item_payload(offer, amount - previous)
        request.session.modified = True
    except (ValueError, TypeError) as error:
        messages.error(request, str(error))
    return redirect('raynoor_cart')


@measure_page("cart")
def cart(request):
    cart_data = request.session.get('raynoor_cart', {})
    rows, subtotal, mixed, issue = inspect_cart(cart_data)
    if not cart_data:
        issue = ''
    context = _context(request)
    account = context['account']
    return render(request, 'api/online_cart.html', {
        **context, 'rows':rows, 'subtotal':subtotal,
        'mixed_prebooking':mixed, 'cart_issue':issue,
        **cart_preview(rows, subtotal, phone=(account.phone or '') if account else '', mixed=mixed, issue=issue),
        'analytics_cart_event':request.session.pop('rn_cart_event', None),
        'meta_cart_event':request.session.pop('rn_meta_cart_event', None),
    })


def _mixed_booking_token(request):
    raw = request.session.get('raynoor_combined_cart_token')
    try:
        token = uuid.UUID(str(raw))
    except (ValueError, TypeError, AttributeError):
        token = uuid.uuid4()
        request.session['raynoor_combined_cart_token'] = str(token)
        request.session.modified = True
    return token


def _save_checkout_address(request, account, zone, address):
    if account and request.POST.get('save_address') == '1':
        if not account.addresses.filter(zone=zone, address=address).exists() and account.addresses.count() < 10:
            account.addresses.create(zone=zone, address=address, label='Delivery address')


def _bind_checkout_phone(account, phone):
    """Call within the checkout transaction. Contact number is not proof of identity."""
    if account is None:
        return None
    locked = OnlineRetailAccount.objects.select_for_update().get(pk=account.pk)
    if locked.phone and locked.phone != phone:
        raise ValueError('Use your account mobile number, or sign out to order as a guest.')
    if not locked.phone:
        if OnlineRetailAccount.objects.filter(phone=phone).exclude(pk=locked.pk).exists():
            raise ValueError('This mobile number cannot be saved to your account. Sign in with your existing account or check out as a guest. No accounts have been merged.')
        try:
            with transaction.atomic():
                locked.phone = phone
                locked.save(update_fields=['phone'])
        except IntegrityError:
            raise ValueError('This mobile number cannot be saved. Sign in with your existing account or check out as a guest.') from None
    return locked


@require_http_methods(['GET','POST'])
@measure_page("checkout")
def checkout(request):
    rows, subtotal, mixed, issue = inspect_cart(request.session.get('raynoor_cart', {}))
    if issue or not rows:
        messages.error(request, issue or 'Your cart is empty.')
        return redirect('raynoor_cart')
    zones = OnlineDeliveryZone.objects.filter(is_active=True)
    account = _account(request)
    field_errors = {}
    error_field = None
    promo_preview = None
    promo_discount = Decimal("0.00")
    preview_phone = request.POST.get('phone','') if request.method == 'POST' else (account.phone or '' if account else '')
    if request.method == 'POST':
        try:
            _limit(request, 'checkout', 15, 3600)
            name = (request.POST.get('name') or '').strip()
            error_field = 'phone'
            phone = _clean_phone(request.POST.get('phone'))
            error_field = None
            address = (request.POST.get('address') or '').strip()
            note = (request.POST.get('note') or '').strip()
            if not (2 <= len(name) <= 120):
                error_field = 'name'
                raise ValueError('Enter your full name.')
            if not (10 <= len(address) <= 500):
                error_field = 'address'
                raise ValueError('Enter a complete Lahore delivery address.')
            if len(note) > 500:
                raise ValueError('Order note is too long.')
            if request.POST.get('website'):
                raise ValueError('Please try again.')
            error_field = 'zone'
            try:
                zone_id = int(request.POST.get('zone_id') or '')
            except (TypeError, ValueError):
                raise ValueError('Select a valid Lahore delivery area.')
            zone = zones.filter(pk=zone_id).first()
            if zone is None or not (zone.own_rider_allowed or zone.third_party_allowed):
                raise ValueError('Select an available Lahore delivery area.')
            error_field = None
            if account and account.phone and account.phone != phone:
                error_field = 'phone'
                raise ValueError('Use your account phone number, or sign out to order as a guest.')
            promo_code = (request.POST.get('promo_code') or '').strip().upper()
            if mixed and request.POST.get('quoted_flash_code'):
                raise ValueError('Stock availability changed. Flash discounts do not apply to combined pre-bookings. Review the updated quote.')
            if promo_code and mixed:
                raise ValueError('Promo codes are available for in-stock checkout only.')
            if request.POST.get('apply_promo'):
                from api.services.online_promotions import quote_promotion
                if not promo_code:
                    raise ValueError('Enter a promo code.')
                promo_preview, promo_discount = quote_promotion(promo_code, phone, [(r['offer'].product, r['amount']) for r in rows], subtotal)
                return render(request, 'api/online_checkout.html', {
                    **_context(request), 'rows':rows, 'subtotal':subtotal, 'zones':zones,
                    'saved_addresses': account.addresses.filter(zone__is_active=True).select_related('zone') if account else [], 'mixed_prebooking':False, 'promo_preview':promo_preview, 'promo_discount':promo_discount,
                })
            if promo_code and not request.POST.get('quoted_discount'):
                raise ValueError('Apply your promo code before placing the order.')
            if mixed:
                # Delivery date and window are agreed by RayNoor staff later.
                # Never accept caller-provided booking or offer IDs as trusted
                # quotation values; all prices come from the current DB.
                token = _mixed_booking_token(request)
                with transaction.atomic():
                    checkout_account = _bind_checkout_phone(account, phone)
                    old = EggPOSManualPrebooking.objects.filter(request_token=token).first()
                    if old and old.channel == 'online':
                        booking = old
                    else:
                        locked_rows, locked_subtotal, locked_mixed, locked_issue = inspect_cart(
                            request.session.get('raynoor_cart', {}), lock=True,
                        )
                        if locked_issue or not locked_rows:
                            raise ValueError(locked_issue or 'Your cart needs to be reviewed.')
                        if not locked_mixed:
                            raise ValueError('All selected products are available now. Refresh and complete normal checkout.')
                        minimum = max(Decimal('1000.00'), cash(zone.minimum_order))
                        if locked_subtotal < minimum:
                            raise ValueError(f'Minimum product order for {zone.name} is Rs {minimum:,.0f} before delivery.')
                        since = timezone.now() - timedelta(hours=24)
                        if EggPOSManualPrebooking.objects.filter(channel='online', customer_phone=phone,
                                                                  created_at__gte=since).count() >= 4:
                            raise ValueError('Today’s pre-booking limit has been reached. Contact RayNoor for help.')
                        booking = EggPOSManualPrebooking.objects.create(
                            request_token=token, customer_name=name, customer_phone=phone,
                            delivery_area=zone.name, online_delivery_zone=zone,
                            online_delivery_address=address,
                            online_delivery_fee_quote=cash(zone.delivery_fee),
                            channel='online', status='awaiting_stock', created_by=None,
                            expected_date=None, notes=note,
                        )
                        units = {1:'jar', 6:'pack6', 12:'dozen', 30:'tray'}
                        EggPOSManualPrebookingLine.objects.bulk_create([
                            EggPOSManualPrebookingLine(
                                booking=booking, product=row['offer'].product,
                                online_offer=row['offer'], quantity=row['count'],
                                unit=units[row['offer'].pack_size],
                                quoted_unit_price=row['offer'].price_per_pack,
                            ) for row in locked_rows
                        ])
                        EggPOSManualPrebookingEvent.objects.create(
                            booking=booking, action='created', actor=None,
                            details=('Combined Online Store request: one tentative delivery fee; '
                                     'all items pending reconfirmation; no reserved stock, cash, invoice or sale.'),
                        )
                    _save_checkout_address(request, checkout_account, zone, address)
                request.session['raynoor_cart'] = {}
                request.session.pop('raynoor_combined_cart_token', None)
                request.session.modified = True
                return redirect('raynoor_combined_prebooking_receipt', token=booking.request_token)
            else:
                # Existing regular checkout and its 20-minute reservation remain unchanged.
                from api.services.website_analytics import attribution
                source, campaign = attribution(request)
                with transaction.atomic():
                    checkout_account = _bind_checkout_phone(account, phone)
                    order = checkout_order(request.session.get('raynoor_cart', {}), account=checkout_account,
                        name=name, phone=phone, address=address, zone=zone, note=note,
                        promo_code=promo_code, expected_discount=(request.POST.get("quoted_discount") if promo_code else request.POST.get('quoted_flash_discount')),
                        expected_flash_code=request.POST.get('quoted_flash_code') if not promo_code else None,
                        marketing_source=source, marketing_campaign=campaign)
                    _save_checkout_address(request, checkout_account, zone, address)
                    purchase = meta_pixel.order_payload(order) if meta_pixel.allowed(request) else None
                    if purchase:
                        meta_capi.enqueue_purchase(request, order, purchase)
                request.session['raynoor_cart'] = {}
                _remember_guest_order(request, order.token)
                request.session.modified = True
                if purchase:
                    request.session['rn_meta_receipt'] = {'token': order.token, 'payload': purchase}
                    return redirect('raynoor_meta_receipt')
                return redirect('raynoor_order_tracking', token=order.token)
        except (ValueError, TypeError, ArithmeticError) as error:
            if error_field or str(error).startswith('This mobile number cannot be saved'):
                field_errors[error_field or 'phone'] = str(error)
            messages.error(request, str(error))
    flash_context = cart_preview(rows, subtotal, phone=preview_phone, mixed=mixed, issue=issue)
    return render(request, 'api/online_checkout.html', {
        **_context(request), **flash_context, 'rows':rows, 'subtotal':subtotal, 'zones':zones,
        'field_errors':field_errors, 'mixed_prebooking':mixed, 'request_token':str(_mixed_booking_token(request)) if mixed else '',
    })


@require_GET
@never_cache
def combined_prebooking_receipt(request, token):
    booking = get_object_or_404(EggPOSManualPrebooking.objects.prefetch_related('lines__product'),
                                request_token=token, channel='online',
                                online_delivery_fee_quote__isnull=False)
    response = render(request, 'api/online_combined_prebooking_receipt.html', {
        **_context(request), 'booking':booking,
    })
    response['Cache-Control'] = 'private, no-store'
    response['X-Robots-Tag'] = 'noindex, nofollow, noarchive'
    response['Referrer-Policy'] = 'no-referrer'
    return response


@require_http_methods(['GET'])
def order_document(request, token):
    """Shareable, print-friendly document bound to the original online order.

    No sale, stock allocation, payment, or journal is created by opening/printing.
    An unguessable order token grants read-only access; avoid sharing it publicly.
    """
    order = get_object_or_404(
        OnlineOrder.objects.select_related('zone', 'pos_sale').prefetch_related('items'),
        token=token,
    )
    is_final = order.status == OnlineOrder.DELIVERED and bool(order.pos_sale_id)
    paid = cash(order.pos_sale.amount_paid) if is_final else Decimal('0.00')
    balance = max(Decimal('0.00'), cash(order.total - paid))
    response = render(request, 'api/online_order_document.html', {
        'order': order, 'is_final': is_final, 'amount_paid': paid,
        'balance_due': balance,
    })
    response['Cache-Control'] = 'private, no-store'
    response['X-Robots-Tag'] = 'noindex, nofollow, noarchive'
    response['Referrer-Policy'] = 'no-referrer'
    return response


# Remember up to five private tracking links in the current browser session.
# This is convenience only: guest access never depends on login/session state.
GUEST_RECENT_ORDERS_KEY = 'raynoor_recent_tracking_tokens'


def _remember_guest_order(request, token):
    tokens = request.session.get(GUEST_RECENT_ORDERS_KEY, [])
    if not isinstance(tokens, list):
        tokens = []
    request.session[GUEST_RECENT_ORDERS_KEY] = [token] + [t for t in tokens if t != token and isinstance(t, str)][:4]
    request.session.modified = True


def _recent_guest_orders(request):
    tokens = request.session.get(GUEST_RECENT_ORDERS_KEY, [])
    if not isinstance(tokens, list):
        return []
    return list(OnlineOrder.objects.filter(token__in=tokens[:5]).only(
        'order_number', 'token', 'status', 'updated_at'
    ).order_by('-created_at')[:5])


def _order_status_context(order):
    expired = bool(order.status == OnlineOrder.RESERVED and order.reserved_until and order.reserved_until <= timezone.now())
    names = ['Order placed', 'Confirmed', 'Packed', 'Out for delivery', 'Delivered']
    indexes = {
        OnlineOrder.RESERVED: 0,
        OnlineOrder.CONFIRMED: 1,
        OnlineOrder.PACKED: 2,
        OnlineOrder.DISPATCHED: 3,
        OnlineOrder.DELIVERED: 4,
    }
    index = indexes.get(order.status, 0)
    cancelled = order.status in (OnlineOrder.CANCELLED, OnlineOrder.EXPIRED) or expired
    descriptions = {
        OnlineOrder.RESERVED: 'We have received your order and are checking availability. We will confirm it shortly.',
        OnlineOrder.CONFIRMED: 'Your order is confirmed. We are preparing your eggs for packing.',
        OnlineOrder.PACKED: 'Your eggs are packed and ready for delivery.',
        OnlineOrder.DISPATCHED: 'Your order is on its way to your Lahore address.',
        OnlineOrder.DELIVERED: 'Your order has been delivered. Thank you for choosing RayNoor.',
    }
    status_label = ('Reservation expired' if expired else order.get_status_display())
    status_note = ('This order is no longer active. Please contact RayNoor before placing a replacement order.'
                   if cancelled else descriptions.get(order.status, 'Check back soon for updates.'))
    steps = []
    for i, name in enumerate(names):
        stage = 'pending' if cancelled else ('done' if i < index else ('current' if i == index else 'pending'))
        if cancelled and i == 0:
            stage = 'done'
        steps.append({'number': i+1, 'label': name, 'state': stage, 'is_current': stage == 'current'})
    return {'expired': expired, 'is_stopped': cancelled, 'status_label': status_label,
            'status_note': status_note, 'progress_steps': steps}


@require_GET
@never_cache
def meta_receipt(request):
    receipt = request.session.get('rn_meta_receipt')
    if not receipt:
        return redirect('raynoor_store')
    if request.GET.get('continue') == '1' or not meta_pixel.allowed(request):
        request.session.pop('rn_meta_receipt', None)
        return redirect('raynoor_order_tracking', token=receipt['token'])
    payload = receipt.pop('payload', None)
    request.session['rn_meta_receipt'] = receipt
    response = render(request, 'api/online_meta_receipt.html', {'meta_purchase': payload})
    response['Cache-Control'] = 'private, no-store'
    response['X-Robots-Tag'] = 'noindex, nofollow, noarchive'
    response['Referrer-Policy'] = 'no-referrer'
    return response


@never_cache
def tracking(request, token):
    order = get_object_or_404(OnlineOrder.objects.select_related('zone').prefetch_related('items'), token=token)
    _remember_guest_order(request, order.token)
    response = render(request, 'api/online_tracking.html', {
        **_context(request), 'order': order, **_order_status_context(order),
        'tracking_link': request.build_absolute_uri(reverse('raynoor_order_tracking', kwargs={'token': order.token})),
    })
    response['Cache-Control'] = 'private, no-store'
    response['X-Robots-Tag'] = 'noindex, nofollow, noarchive'
    response['Referrer-Policy'] = 'no-referrer'
    return response


@require_http_methods(['GET', 'POST'])
@never_cache
def lookup_order_status(request):
    """Public status-only lookup; never reveals a private invoice/tracking token.

    Customers who retained the private tracking URL can see full order details.
    Customers who lost it can check status with order reference and matching
    checkout phone without login or SMS charges.
    """
    order = None
    lookup_error = ''
    if request.method == 'POST':
        try:
            # Throttle even invalid formats and nonexistent references.
            _limit(request, 'guest_status_lookup', 8, 3600)
            number = (request.POST.get('order_number') or '').strip().upper()
            phone = _clean_phone(request.POST.get('phone'))
            if not re.fullmatch(r'RNWEB-\d{6,12}', number):
                raise ValueError('Invalid reference')
            order = OnlineOrder.objects.filter(order_number=number, customer_phone=phone).only(
                'order_number', 'status', 'updated_at', 'reserved_until'
            ).first()
            if order is None:
                raise ValueError('Order not found')
        except ValueError as error:
            # Generic response prevents enumeration of order numbers and phones.
            lookup_error = ('Too many attempts. Please try again later.' if 'Too many attempts' in str(error)
                            else 'No matching order found. Check the order number and checkout phone.')
    response = render(request, 'api/online_order_lookup.html', {
        **_context(request), 'lookup_order': order, 'lookup_error': lookup_error,
        'status_context': _order_status_context(order) if order else None,
        'recent_orders': _recent_guest_orders(request),
    })
    response['Cache-Control'] = 'private, no-store'
    response['X-Robots-Tag'] = 'noindex, nofollow, noarchive'
    response['Referrer-Policy'] = 'same-origin'
    return response


@never_cache
@require_http_methods(['GET','POST'])
def retail_register(request):
    from api.views.customer_accounts import page, normalize_email, safe_customer_next
    next_url = safe_customer_next(request.POST.get('next') if request.method == 'POST' else request.GET.get('next'))
    if _account(request):
        return redirect(next_url or reverse('raynoor_account'))
    if request.method == 'POST':
        try:
            _limit(request, 'register', 5, 86400)
            name = (request.POST.get('name') or '').strip()
            phone = _clean_phone(request.POST.get('phone'))
            password = request.POST.get('password') or ''
            email = normalize_email(request.POST.get('email')) if request.POST.get('email') else ''
            if len(name) < 2 or len(name) > 120:
                raise ValueError('Enter your name.')
            if 'confirmation' in request.POST and password != request.POST.get('confirmation'):
                raise ValueError('Passwords do not match.')
            validate_password(password)
            account = OnlineRetailAccount.objects.create(name=name, phone=phone, email=email, password_hash=make_password(password))
            _start_retail_session(request, account, remember=request.POST.get('remember') == '1')
            messages.success(request, 'Welcome to RayNoor! You can verify your email from My Account.')
            return redirect(next_url or reverse('raynoor_account'))
        except (ValueError, IntegrityError, ValidationError) as error:
            messages.error(request, 'Unable to register. Check your details or use sign-in.' if isinstance(error, IntegrityError) else (' '.join(error.messages) if isinstance(error, ValidationError) else str(error)))
    return page(request, 'online_account_login.html', register=True, next_url=next_url)


@never_cache
@require_http_methods(['GET','POST'])
def retail_login(request):
    from api.views.customer_accounts import page, normalize_email, safe_customer_next
    next_url = safe_customer_next(request.POST.get('next') if request.method == 'POST' else request.GET.get('next'))
    if _account(request):
        return redirect(next_url or reverse('raynoor_account'))
    if request.method == 'POST':
        try:
            _limit(request, 'login', 12, 3600)
            identifier = (request.POST.get('identifier') or request.POST.get('phone') or '').strip()
            password = request.POST.get('password') or ''
            if '@' in identifier:
                account = OnlineRetailAccount.objects.filter(verified_email=normalize_email(identifier)).first()
            else:
                account = OnlineRetailAccount.objects.filter(phone=_clean_phone(identifier)).first()
            # Perform hashing work for missing identities too.
            if not account:
                make_password(password)
                raise ValueError('Incorrect email, mobile number or password.')
            if not check_password(password, account.password_hash):
                raise ValueError('Incorrect email, mobile number or password.')
            _start_retail_session(request, account, remember=request.POST.get('remember') == '1')
            return redirect(next_url or reverse('raynoor_account'))
        except (ValueError, ValidationError) as error:
            messages.error(request, str(error) if 'Too many attempts' in str(error) else 'Incorrect email, mobile number or password.')
    return page(request, 'online_account_login.html', register=False, next_url=next_url)


@require_POST
def retail_logout(request):
    for key in ('raynoor_retail_account', 'raynoor_retail_auth_stamp', 'rn_retail_expiry', 'rn_google_pending', 'rn_google_flow', 'raynoor_recent_tracking_tokens'):
        request.session.pop(key, None)
    request.session.cycle_key()
    return redirect('raynoor_store')


@never_cache
def account_orders(request):
    from api.views.customer_accounts import page
    account = _account(request)
    if account is None:
        return redirect('raynoor_retail_login')
    orders = OnlineOrder.objects.filter(account=account).select_related('zone', 'pos_sale').order_by('-created_at')[:50]
    grants = account.invoice_access.filter(sale__is_reversed=False).select_related('sale').exclude(sale__online_order__account__isnull=False, sale__online_order__account__in=OnlineRetailAccount.objects.exclude(pk=account.pk)).order_by('-approved_at')[:50]
    return page(request, 'online_account_orders.html', orders=orders, grants=grants)


def _require_admin(request):
    if not request.user.is_authenticated or not (request.user.is_staff or request.user.is_superuser):
        raise Http404('Not found')


def _can_manage_shop_settings(user):
    """Only owner/superuser or a Django admin explicitly granted both model permissions."""
    return bool(user.is_authenticated and user.is_active and (
        user.is_superuser or (
            user.is_staff and user.has_perms((
                'api.add_onlineoffer', 'api.change_onlineoffer',
                'api.add_onlinedeliveryzone', 'api.change_onlinedeliveryzone',
            ))
        )
    ))


@require_http_methods(['GET', 'POST'])
def shop_setup(request):
    """A discoverable product/area setup screen inside Egg POS; no migration needed."""
    if not _can_manage_shop_settings(request.user):
        raise Http404('Not found')

    offers = OnlineOffer.objects.select_related('product').defer('photo_data').order_by('sort_order', 'id')
    zones = OnlineDeliveryZone.objects.all().order_by('name')
    try:
        offer_id = int(request.POST.get('object_id') or 0) if request.method == 'POST' and request.POST.get('kind') == 'offer' else int(request.GET.get('offer') or 0)
        zone_id = int(request.POST.get('object_id') or 0) if request.method == 'POST' and request.POST.get('kind') == 'zone' else int(request.GET.get('zone') or 0)
    except (TypeError, ValueError):
        raise Http404('Invalid configuration item')
    offer_instance = get_object_or_404(OnlineOffer, pk=offer_id) if offer_id else None
    zone_instance = get_object_or_404(OnlineDeliveryZone, pk=zone_id) if zone_id else None
    offer_form = OnlineOfferSetupForm(instance=offer_instance)
    zone_form = OnlineDeliveryZoneSetupForm(instance=zone_instance)

    if request.method == 'POST':
        kind = request.POST.get('kind')
        if kind == 'offer':
            offer_form = OnlineOfferSetupForm(request.POST, request.FILES, instance=offer_instance)
            if offer_form.is_valid():
                gallery_uploads = request.FILES.getlist('gallery_photos')
                remove_values = request.POST.getlist('remove_gallery')
                try:
                    removal_ids = [int(value) for value in remove_values]
                    if len(removal_ids) != len(set(removal_ids)) or any(value <= 0 for value in removal_ids):
                        raise ValueError
                except (ValueError, TypeError):
                    offer_form.add_error(None, 'Invalid gallery photo selection.')
                else:
                    existing = offer_instance.gallery_photos.count() if offer_instance else 0
                    valid_ids = list(offer_instance.gallery_photos.filter(pk__in=removal_ids).values_list('pk', flat=True)) if offer_instance else []
                    if len(valid_ids) != len(removal_ids):
                        offer_form.add_error(None, 'One or more photos do not belong to this product listing.')
                    elif existing - len(valid_ids) + len(gallery_uploads) > 4:
                        offer_form.add_error(None, 'Keep at most four gallery photos in addition to the main photo.')
                    else:
                        prepared = []
                        for upload in gallery_uploads:
                            try:
                                prepared.append(prepare_offer_photo(upload))
                            except ValidationError as exc:
                                offer_form.add_error(None, f'{upload.name}: {"; ".join(exc.messages)}')
                        if not offer_form.errors:
                            with transaction.atomic():
                                offer = offer_form.save()
                                if valid_ids:
                                    offer.gallery_photos.filter(pk__in=valid_ids).delete()
                                next_order = (offer.gallery_photos.order_by('-sort_order').values_list('sort_order', flat=True).first() or 0) + 1
                                for index, data in enumerate(prepared):
                                    OnlineOfferGalleryPhoto.objects.create(
                                        offer=offer, photo_data=data,
                                        alt_text=f'{offer.title or offer.product.name} – additional view {index + 1}',
                                        sort_order=next_order + index,
                                    )
                            messages.success(request, 'Retail product listing and photos saved.')
                            return redirect('raynoor_shop_setup')
        elif kind == 'zone':
            zone_form = OnlineDeliveryZoneSetupForm(request.POST, instance=zone_instance)
            if zone_form.is_valid():
                zone_form.save()
                messages.success(request, 'Lahore delivery area saved.')
                return redirect('raynoor_shop_setup')
        else:
            raise Http404('Unknown setup action')

    def field_value(kind, name, fallback=''):
        if request.method == 'POST' and request.POST.get('kind') == kind:
            return (request.POST.get(name) or '')
        target = offer_instance if kind == 'offer' else zone_instance
        if target is None:
            return fallback
        return str(getattr(target, name, fallback) or fallback)

    def checkbox_value(kind, name, default=False):
        if request.method == 'POST' and request.POST.get('kind') == kind:
            return name in request.POST
        target = offer_instance if kind == 'offer' else zone_instance
        return bool(getattr(target, name, default))

    offer_values = {
        'product': field_value('offer', 'product_id'),
        'pack_size': field_value('offer', 'pack_size', '12'),
        'title': field_value('offer', 'title'),
        'price_per_pack': field_value('offer', 'price_per_pack'),
        'photo_fit': field_value('offer', 'photo_fit', 'contain'),
        'photo_position': field_value('offer', 'photo_position', 'center'),
        'photo_alt': field_value('offer', 'photo_alt'),
        'description': field_value('offer', 'description'),
        'seo_title': field_value('offer', 'seo_title'),
        'seo_description': field_value('offer', 'seo_description'),
        'egg_weight_label': field_value('offer', 'egg_weight_label'),
        'sort_order': field_value('offer', 'sort_order', '0'),
        'is_active': checkbox_value('offer', 'is_active'),
        'prebooking_enabled': checkbox_value('offer', 'prebooking_enabled'),
        'meta_catalogue_enabled': checkbox_value('offer', 'meta_catalogue_enabled'),
    }
    zone_values = {
        'name': field_value('zone', 'name'),
        'delivery_fee': field_value('zone', 'delivery_fee', '0'),
        'minimum_order': field_value('zone', 'minimum_order', '0'),
        'own_rider_allowed': checkbox_value('zone', 'own_rider_allowed', True),
        'third_party_allowed': checkbox_value('zone', 'third_party_allowed', True),
        'is_active': checkbox_value('zone', 'is_active'),
    }
    return render(request, 'api/online_shop_setup.html', {
        'offer_values': offer_values, 'zone_values': zone_values,
        'products': EggPOSProduct.objects.select_related('retail_packing_recipe__primary_packaging_material').order_by('name'),
        'offers': offers, 'zones': zones, 'offer_form': offer_form, 'zone_form': zone_form,
        'edit_offer': offer_instance, 'edit_zone': zone_instance,
        'edit_gallery': offer_instance.gallery_photos.defer('photo_data') if offer_instance else [],
        'product_count': EggPOSProduct.objects.filter(is_active=True).count(),
        'active_offer_count': offers.filter(is_active=True, product__is_active=True).count(),
        'active_zone_count': zones.filter(is_active=True).count(),
    })


def admin_orders(request):
    _require_admin(request)
    orders = OnlineOrder.objects.select_related('zone','pos_sale').order_by('-created_at')[:150]
    return render(request, 'api/online_admin_orders.html', {'orders':orders})


def admin_order_detail(request, order_id):
    _require_admin(request)
    order = get_object_or_404(OnlineOrder.objects.select_related('zone','pos_sale').prefetch_related('items__source_allocations'), pk=order_id)
    from api.services.egg_pos_mixed_sources import source_products, source_available, packed_source_reserved
    packing_rows = []
    for item in order.items.all():
        selected = {a.source_product_id: a.quantity for a in item.source_allocations.all()}
        source_rows = []
        for source in source_products(item.product_id):
            physical = source_available(source.pk)
            held_by_others = packed_source_reserved(source.pk, excluding_order=order.pk)
            source_rows.append({'sku': source.sku, 'id': source.pk, 'available': max(0, physical - held_by_others),
                                'selected': selected.get(source.pk, item.egg_quantity if not selected and source_products(item.product_id).count() == 1 else 0)})
        packing_rows.append({'item': item, 'sources': source_rows})
    return render(request, 'api/online_admin_order_detail.html', {'order':order, 'packing_rows':packing_rows})


@require_POST
def admin_order_action(request, order_id):
    _require_admin(request)
    try:
        requested_action = request.POST.get('action') or ''
        if requested_action in ('settle', 'change_fee') or (requested_action == 'repack' and OnlineOrder.objects.filter(pk=order_id, status=OnlineOrder.DISPATCHED).exists()):
            if not request.user.check_password(request.POST.get('admin_password') or ''):
                raise ValueError('Enter your correct admin password to confirm this financial action.')
        if requested_action == 'repack' and OnlineOrder.objects.filter(pk=order_id, status=OnlineOrder.DISPATCHED).exists() and len((request.POST.get('reason') or '').strip()) < 4:
            raise ValueError('A reason is required to revise an already dispatched carton.')
        source_allocations = {}
        if requested_action in ('pack', 'repack'):
            from api.services.egg_pos_mixed_sources import source_products
            target_order = OnlineOrder.objects.prefetch_related('items').get(pk=order_id)
            for item in target_order.items.all():
                source_allocations[item.pk] = {}
                for source in source_products(item.product_id):
                    key = f'sku_qty_{item.pk}_{source.pk}'
                    if key in request.POST:
                        source_allocations[item.pk][source.pk] = request.POST[key]
        action_order(order_id, request.user, requested_action,
            delivery_method=request.POST.get('delivery_method') or '',
            rider_name=request.POST.get('rider_name') or '',
            reference=request.POST.get('tracking_reference') or '',
            actual_cost=request.POST.get('delivery_cost') or '0',
            reason=request.POST.get('reason') or '',
            customer_delivery_fee=request.POST.get('customer_delivery_fee'),
            source_allocations=source_allocations)
        messages.success(request, 'Order updated successfully.')
    except (ValueError, ArithmeticError) as error:
        messages.error(request, str(error))
    return redirect('raynoor_admin_order_detail', order_id=order_id)
