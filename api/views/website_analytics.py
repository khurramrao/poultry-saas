from datetime import timedelta, date
from django.core.paginator import Paginator
from django.db.models import Count, Q, Sum, F
from django.http import Http404
from django.shortcuts import render, redirect, get_object_or_404
from django.utils import timezone
from django.contrib import messages
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods
from api.models.online_shop import OnlineTrafficDaily, OnlineMarketingLink, OnlineOffer, OnlineOrder, OnlineOrderItem
from api.services.website_analytics import SOURCES, clean_slug, tracking_link
from api.services.ga4_reporting import reports


@never_cache
@require_http_methods(['GET', 'POST'])
def dashboard(request):
    if not (request.user.is_authenticated and request.user.is_active and request.user.is_superuser):
        raise Http404('Not found')
    offers = OnlineOffer.objects.filter(is_active=True, product__is_active=True).select_related('product').defer('photo_data')
    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'delete':
            get_object_or_404(OnlineMarketingLink, pk=request.POST.get('link_id')).delete()
            messages.success(request, 'Saved link removed. Previously shared URLs still work.')
        elif action == 'save':
            source = request.POST.get('source', '')
            campaign_raw = request.POST.get('campaign', '').strip()
            content_raw = request.POST.get('content', '').strip()
            campaign, content = clean_slug(campaign_raw), clean_slug(content_raw)
            name = request.POST.get('name', '').strip()
            offer_id = request.POST.get('offer', '')
            if source not in SOURCES or not 1 <= len(name) <= 100 or (campaign_raw and not campaign) or (content_raw and not content) or (offer_id and not offer_id.isdigit()):
                messages.error(request, 'Enter a name and valid source. Campaign/content must be short slugs such as december-sale; never use customer information.')
            else:
                offer = get_object_or_404(offers, pk=offer_id) if offer_id else None
                OnlineMarketingLink.objects.create(name=name, source=source, campaign=campaign, content=content, offer=offer)
                messages.success(request, 'Tracking link saved.')
        else:
            raise Http404('Invalid action')
        return redirect('raynoor_analytics')
    today = timezone.localdate()
    period = request.GET.get('period', '7')
    if period not in ('today','yesterday','7','30','custom'): period='7'
    end = today
    start = today - timedelta(days=6 if period=='7' else 29 if period=='30' else 0)
    if period == 'yesterday': start = end = today - timedelta(days=1)
    if period == 'custom':
        try:
            start, end = date.fromisoformat(request.GET.get('start','')), date.fromisoformat(request.GET.get('end',''))
            if start > end or end > today or (end-start).days > 365: raise ValueError
        except ValueError:
            messages.error(request,'Choose a valid date range of up to 366 days, ending no later than today.')
            period='7'; start=today-timedelta(days=6); end=today
    orders = OnlineOrder.objects.filter(created_at__date__range=(start,end))
    delivered = Q(status=OnlineOrder.DELIVERED, pos_sale__isnull=False, pos_sale__is_reversed=False)
    metrics = orders.aggregate(placed=Count('pk'), delivered=Count('pk',filter=delivered), revenue=Sum(F('subtotal')-F('promo_discount'),filter=delivered,default=0), discounts=Sum('promo_discount',filter=delivered,default=0))
    sources = orders.values('marketing_source','marketing_campaign').annotate(placed=Count('pk'), delivered=Count('pk',filter=delivered), revenue=Sum(F('subtotal')-F('promo_discount'),filter=delivered,default=0)).order_by('-placed','marketing_source','marketing_campaign')[:100]
    products = OnlineOrderItem.objects.filter(order__in=orders.filter(delivered)).values('product__sku','product_name').annotate(packs=Sum('pack_count'), gross=Sum('line_total')).order_by('-packs')[:50]
    saved = Paginator(OnlineMarketingLink.objects.all(),25).get_page(request.GET.get('page'))
    for link in saved: link.url = tracking_link(link.source,link.campaign,link.content,link.offer_id)
    defaults = [(s.title(),tracking_link(s)) for s in SOURCES] + [('WhatsApp · RNVIP5',tracking_link('whatsapp','rnvip5'))]
    traffic = OnlineTrafficDaily.objects.filter(day__range=(start,end))
    traffic_events = list(traffic.values('event').annotate(total=Sum('count')).order_by('event'))
    traffic_sources = list(traffic.exclude(event='cart_add').values('source').annotate(total=Sum('count')).order_by('-total'))
    traffic_products = list(traffic.filter(event='product').values('offer_key').annotate(total=Sum('count')).order_by('-total')[:50])
    names = dict(OnlineOffer.objects.filter(pk__in=[r['offer_key'] for r in traffic_products]).values_list('pk','product__name'))
    for row in traffic_products: row['name'] = names.get(row['offer_key'], 'Removed offer')
    return render(request,'api/website_analytics.html',dict(metrics=metrics,sources=sources,products=products,offers=offers,platforms=SOURCES,defaults=defaults,saved=saved,period=period,start=start,end=end,ga=reports(start,end),traffic_events=traffic_events,traffic_sources=traffic_sources,traffic_products=traffic_products))
