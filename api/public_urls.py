"""Customer-facing routes; API, staff and registered Google callback remain unchanged."""
from functools import wraps
from xml.etree.ElementTree import Element, SubElement, tostring
import re

from django.conf import settings
from django.http import Http404, HttpResponse, HttpResponsePermanentRedirect, HttpResponseRedirect
from django.shortcuts import get_object_or_404
from django.urls import path, register_converter, reverse
from django.views.decorators.http import require_safe

from api.models.online_shop import OnlineOffer
from api.models.public_offer_urls import OnlineOfferSlug
from api.services.public_slugs import canonical_slug, ensure_offer_slug, SLUG_PATTERN
from api.views import online_shop, customer_accounts, online_password_reset, public_pages
from api.views.shop_sections import category_page, published_sections
from importlib.util import find_spec


class PublicOfferConverter:
    # The converter accepts existing numeric offer IDs ONLY when reversing
    # a URL. Requests themselves use a descriptive slug.
    regex = SLUG_PATTERN

    def to_python(self, value):
        return value

    def to_url(self, value):
        if isinstance(value, int) or str(value).isdigit():
            value = canonical_slug(value)
        if not value or not isinstance(value, str) or not re.fullmatch(self.regex, value):
            raise ValueError('Invalid product slug')
        return value


register_converter(PublicOfferConverter, 'offer_slug')


def redirect_to(request, name, *, permanent=False, kwargs=None):
    destination = reverse(name, kwargs=kwargs or {})
    query = request.GET.urlencode()
    if query:
        destination += '?' + query
    response = (HttpResponsePermanentRedirect if permanent else HttpResponseRedirect)(destination)
    if not permanent:
        response['Cache-Control'] = 'private, no-store'
        response['X-Robots-Tag'] = 'noindex, nofollow'
        response['Referrer-Policy'] = 'no-referrer'
    return response


def private_page(view):
    """Do not index or cache session-specific cart and checkout responses."""
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        response = view(request, *args, **kwargs)
        response['Cache-Control'] = 'private, no-store'
        response['X-Robots-Tag'] = 'noindex, nofollow, noarchive'
        return response
    return wrapped


def legacy_page(view, name, *, permanent=False):
    """Do not redirect POSTs: stale checkout and account forms must still work."""
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if request.method in ('GET', 'HEAD'):
            return redirect_to(request, name, permanent=permanent, kwargs=kwargs)
        return view(request, *args, **kwargs)
    return wrapped


def published_slug(value):
    return get_object_or_404(OnlineOfferSlug.objects.select_related('offer').defer('offer__photo_data'),
                             slug=value, offer__is_active=True, offer__product__is_active=True)


@require_safe
def legacy_product(request, offer_id):
    offer = get_object_or_404(OnlineOffer.objects.select_related('product').defer('photo_data'),
                              pk=offer_id, is_active=True, product__is_active=True)
    # Protect legacy or bulk-imported rows created outside the new save hook.
    slug = canonical_slug(offer.pk) or ensure_offer_slug(offer)
    return redirect_to(request, 'raynoor_product_detail', permanent=True,
                       kwargs={'offer_id': slug})


@require_safe
def public_product(request, offer_id):
    row = published_slug(offer_id)
    if not row.is_current:
        current = canonical_slug(row.offer_id)
        if not current:
            raise Http404('Product not found')
        return redirect_to(request, 'raynoor_product_detail', permanent=True,
                           kwargs={'offer_id': current})
    # The existing product page is GET-only. Answer HEAD after the same
    # publication checks, without recording a visit or rendering the body.
    if request.method == 'HEAD':
        return HttpResponse()
    # Keep underlying stock, visibility, analytics and product logic unchanged.
    return online_shop.product_detail(request, offer_id=row.offer_id)


def public_prebook(request, offer_id):
    row = published_slug(offer_id)
    if not row.is_current and request.method in ('GET', 'HEAD'):
        return redirect_to(request, 'raynoor_online_prebooking', kwargs={'offer_id': row.offer_id})
    return online_shop.online_prebooking(request, offer_id=row.offer_id)


def legacy_prebook(request, offer_id):
    if request.method in ('GET', 'HEAD'):
        offer = get_object_or_404(OnlineOffer.objects.select_related('product').defer('photo_data'),
                                  pk=offer_id, is_active=True, product__is_active=True, prebooking_enabled=True)
        slug = canonical_slug(offer.pk) or ensure_offer_slug(offer)
        return redirect_to(request, 'raynoor_online_prebooking', kwargs={'offer_id': slug})
    return online_shop.online_prebooking(request, offer_id=offer_id)


def public_origin():
    return (getattr(settings, 'RAYNOOR_PUBLIC_SITE_URL', '') or 'https://raynoororganics.com').rstrip('/')


@require_safe
def sitemap(request):
    """Only public, canonical, published URLs; no account, invoice or tracking tokens."""
    root = Element('urlset', xmlns='http://www.sitemaps.org/schemas/sitemap/0.9')
    origin = public_origin()
    names = ('home', 'raynoor_store', 'raynoor_goats_public', 'raynoor_poultry_public',
             'raynoor_technology_public', 'raynoor_investors_public', 'raynoor_about_public')
    urls = [reverse(name) for name in names]
    urls.extend(section.url for section in published_sections().values())
    rows = OnlineOfferSlug.objects.filter(is_current=True, offer__is_active=True,
                                          offer__product__is_active=True).order_by('slug')
    urls.extend(reverse('raynoor_product_detail', kwargs={'offer_id': slug})
                for slug in rows.values_list('slug', flat=True))
    for url in urls:
        SubElement(SubElement(root, 'url'), 'loc').text = origin + url
    return HttpResponse(tostring(root, encoding='utf-8', xml_declaration=True),
                        content_type='application/xml; charset=utf-8')


@require_safe
def robots(request):
    return HttpResponse('User-agent: *\nDisallow: /admin/\nDisallow: /staff/\n'
                        'Disallow: /investor/login/\nSitemap: ' + public_origin() + '/sitemap.xml\n',
                        content_type='text/plain; charset=utf-8')


# These intercept only known legacy browser GET/HEAD routes before api.urls.
# Tokens, product images, API feeds, Google callback and all other APIs
# continue to be handled by the existing API URLconf.
legacy_urlpatterns = [
    path('api/shop/', legacy_page(online_shop.storefront, 'raynoor_store', permanent=True), name='raynoor_store'),
    path('api/shop/product/<int:offer_id>/', legacy_product, name='raynoor_product_detail'),
    path('api/shop/prebook/<int:offer_id>/', legacy_prebook, name='raynoor_online_prebooking'),
    path('api/shop/cart/', legacy_page(private_page(online_shop.cart), 'raynoor_cart'), name='raynoor_cart'),
    path('api/shop/checkout/', legacy_page(private_page(online_shop.checkout), 'raynoor_checkout'), name='raynoor_checkout'),
    path('api/shop/track/', legacy_page(online_shop.lookup_order_status, 'raynoor_order_lookup'), name='raynoor_order_lookup'),
    path('api/shop/sign-in/', legacy_page(online_shop.retail_login, 'raynoor_retail_login'), name='raynoor_retail_login'),
    path('api/shop/register/', legacy_page(online_shop.retail_register, 'raynoor_retail_register'), name='raynoor_retail_register'),
    path('api/shop/my-orders/', legacy_page(online_shop.account_orders, 'raynoor_account'), name='raynoor_account'),
    path('api/shop/my-account/profile/', legacy_page(customer_accounts.account_profile, 'raynoor_profile'), name='raynoor_profile'),
    path('api/shop/forgot-password/', legacy_page(online_password_reset.request_reset, 'raynoor_retail_forgot_password'), name='raynoor_retail_forgot_password'),
    path('api/shop/email-recovery/', legacy_page(customer_accounts.email_reset_request, 'raynoor_email_forgot'), name='raynoor_email_forgot'),
    path('goats-qurbani/', legacy_page(public_pages.goats_qurbani, 'raynoor_goats_public', permanent=True), name='raynoor_goats_public'),
]

# Add after api.urls so existing reverse() route names prefer these clean paths.
urlpatterns = [
    path('shop/', online_shop.storefront, name='raynoor_store'),
    path('shop/<slug:slug>/', category_page, name='raynoor_section'),
    path('products/<offer_slug:offer_id>/', public_product, name='raynoor_product_detail'),
    path('products/<offer_slug:offer_id>/pre-book/', public_prebook, name='raynoor_online_prebooking'),
    path('cart/', private_page(online_shop.cart), name='raynoor_cart'),
    path('cart/update/', online_shop.cart_change, name='raynoor_cart_update'),
    path('checkout/', private_page(online_shop.checkout), name='raynoor_checkout'),
    path('booking/<uuid:token>/', online_shop.combined_prebooking_receipt, name='raynoor_combined_prebooking_receipt'),
    path('track-order/', online_shop.lookup_order_status, name='raynoor_order_lookup'),
    path('track-order/<str:token>/', online_shop.tracking, name='raynoor_order_tracking'),
    path('track-order/<str:token>/invoice/', online_shop.order_document, name='raynoor_order_document'),
    path('my-account/', online_shop.account_orders, name='raynoor_account'),
    path('my-account/sign-in/', online_shop.retail_login, name='raynoor_retail_login'),
    path('my-account/register/', online_shop.retail_register, name='raynoor_retail_register'),
    path('my-account/sign-out/', online_shop.retail_logout, name='raynoor_retail_logout'),
    path('my-account/profile/', customer_accounts.account_profile, name='raynoor_profile'),
    path('my-account/forgot-password/', online_password_reset.request_reset, name='raynoor_retail_forgot_password'),
    path('my-account/reset-password/<int:reset_id>/<str:token>/', online_password_reset.reset_password, name='raynoor_retail_reset_password'),
    path('my-account/verify-email/<str:token>/', customer_accounts.verify_email, name='raynoor_verify_email'),
    path('my-account/email-recovery/', customer_accounts.email_reset_request, name='raynoor_email_forgot'),
    path('my-account/email-reset/<str:token>/', customer_accounts.email_reset, name='raynoor_email_reset'),
    path('my-account/invoice/<int:sale_id>/', customer_accounts.account_invoice, name='raynoor_account_invoice'),
    path('my-account/reorder/<int:order_id>/', customer_accounts.reorder, name='raynoor_reorder'),
    path('my-account/google/start/', customer_accounts.google_start, name='raynoor_google_start'),
    path('my-account/google/complete/', customer_accounts.google_complete, name='raynoor_google_complete'),
    # Keep /api/shop/google/callback/ as the sole registered callback.
    path('services/bakra-palai/', public_pages.goats_qurbani, name='raynoor_goats_public'),
    path('sitemap.xml', sitemap, name='raynoor_sitemap'),
    path('robots.txt', robots, name='raynoor_robots'),
]


# The Palai and Meta releases were shipped independently. Keep the old API
# links available even if the last installed URL file contained only one set.
if find_spec('api.views.palai'):
    from api.views.palai import palai_status
    urlpatterns.extend([
        path('api/palai/status/<uuid:token>/', palai_status, name='raynoor_palai_status'),
        path('services/bakra-palai/status/<uuid:token>/', palai_status, name='raynoor_palai_status'),
    ])

if hasattr(OnlineOffer, 'meta_catalogue_enabled') and find_spec('api.views.meta_catalogue'):
    from api.views.meta_catalogue import product_feed
    urlpatterns.append(path('api/shop/meta-catalogue.csv', product_feed, name='raynoor_meta_catalogue'))

if hasattr(online_shop, 'meta_receipt'):
    urlpatterns.append(path('api/shop/order-confirmed/', online_shop.meta_receipt, name='raynoor_meta_receipt'))
