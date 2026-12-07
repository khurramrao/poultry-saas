from datetime import timedelta
from decimal import Decimal
from django import forms
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Count, Q, Sum, F
from django.http import Http404
from django.shortcuts import render, redirect, get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods
from api.models.online_shop import OnlinePromotion, OnlineOrder
from api.models.egg_pos import EggPOSProduct, RetailProductCategory


class PromotionForm(forms.ModelForm):
    admin_password = forms.CharField(widget=forms.PasswordInput(attrs={'autocomplete':'current-password'}))
    class Meta:
        model = OnlinePromotion
        fields = ('code','is_flash','show_on_home','flash_pack_limit','is_active','starts_at','ends_at','discount_type','discount_value','minimum_subtotal','maximum_discount','budget','per_customer_limit','customer_limit_period','total_limit','eligibility','allowed_phones','categories','products')
        widgets = {name: forms.DateTimeInput(format='%Y-%m-%dT%H:%M', attrs={'type':'datetime-local'}) for name in ('starts_at','ends_at')}
        widgets.update({'allowed_phones':forms.Textarea(attrs={'rows':2}), 'categories':forms.SelectMultiple(attrs={'size':5}), 'products':forms.SelectMultiple(attrs={'size':7})})
    def __init__(self,*args,user,**kwargs):
        super().__init__(*args,**kwargs)
        self.user=user
        self.fields['code'].widget.attrs['autocomplete']='off'
        self.fields['is_flash'].help_text='Tick for automatic public discounts; leave unticked for private coupon codes.'
        self.fields['flash_pack_limit'].help_text='Total discounted packs across all orders; entire eligible portion must fit the remaining limit.'
        self.fields['categories'].queryset=RetailProductCategory.objects.order_by('name')
        self.fields['products'].queryset=EggPOSProduct.objects.order_by('name')
        self.fields['products'].label_from_instance=lambda p: f'{p.name} · {p.sku}'
        for key in ('starts_at','ends_at'):
            self.fields[key].input_formats=['%Y-%m-%dT%H:%M','%Y-%m-%dT%H:%M:%S']
        for key in ('maximum_discount','budget','total_limit','per_customer_limit'):
            self.fields[key].help_text='Leave blank for unlimited.'
        self.fields['categories'].help_text='Ctrl / Cmd to select multiple. Both category and product selections empty means all products.'
        self.fields['products'].help_text='Selected products or selected categories qualify.'
        if self.instance.pk and self.instance.orders.exists():
            self.fields['code'].disabled=True
            self.fields['is_flash'].disabled=True
    def clean(self):
        cleaned = super().clean()
        if cleaned.get('is_flash') and not (cleaned.get('products') or cleaned.get('categories')):
            self.add_error('products','Select at least one product or category for a public flash sale.')
        return cleaned
    def clean_code(self):
        return self.cleaned_data['code'].strip().upper()
    def clean_admin_password(self):
        if not self.user.check_password(self.cleaned_data['admin_password']):
            raise forms.ValidationError('Incorrect admin password.')
        return ''


def stats(qs):
    used=~Q(orders__status__in=[OnlineOrder.CANCELLED,OnlineOrder.EXPIRED]) & Q(orders__isnull=False)
    delivered=Q(orders__status=OnlineOrder.DELIVERED)
    posted=delivered & Q(orders__pos_sale__isnull=False,orders__pos_sale__is_reversed=False)
    return qs.annotate(used_count=Count('orders',filter=used), delivered_count=Count('orders',filter=delivered), committed=Sum('orders__promo_discount',filter=used,default=Decimal('0')), spent=Sum('orders__promo_discount',filter=delivered,default=Decimal('0')), revenue=Sum(F('orders__subtotal')-F('orders__promo_discount'),filter=delivered,default=Decimal('0')), posted_profit=Sum('orders__pos_sale__profit_total',filter=posted,default=Decimal('0')), flash_packs_used=Sum('orders__flash_packs',filter=used,default=0))


@never_cache
@require_http_methods(['GET','POST'])
def dashboard(request):
    # Restrict campaign terms and customer redemption details to owners.
    if not (request.user.is_authenticated and request.user.is_active and request.user.is_superuser):
        raise Http404('Not found')
    base=OnlinePromotion.objects.all()
    now=timezone.now()
    form=None
    if request.method=='POST':
        action=request.POST.get('action')
        if action not in ('save','toggle'):
            raise Http404('Invalid action')
        with transaction.atomic():
            ident=request.POST.get('id')
            instance=get_object_or_404(base.select_for_update(),pk=ident) if ident and ident.isdigit() else None
            if ident and instance is None:
                raise Http404('Invalid promotion')
            if action=='toggle':
                if instance is None: raise Http404('Not found')
                if not request.user.check_password(request.POST.get('admin_password','')):
                    from django.contrib import messages
                    messages.error(request,'Incorrect admin password. No change made.')
                else:
                    instance.is_active=not instance.is_active
                    instance.save(update_fields=['is_active'])
                    from django.contrib import messages
                    messages.success(request,'Promotion status updated.')
                return redirect('raynoor_promotions')
            form=PromotionForm(request.POST,instance=instance,user=request.user)
            if form.is_valid():
                try:
                    with transaction.atomic(): form.save()
                except IntegrityError:
                    form.add_error('code','This code already exists.')
                else:
                    from django.contrib import messages
                    messages.success(request,'Promotion saved.')
                    return redirect('raynoor_promotions')
    elif request.GET.get('edit') or request.GET.get('duplicate'):
        ident=request.GET.get('edit') or request.GET.get('duplicate')
        if not ident.isdigit(): raise Http404('Invalid promotion')
        source=get_object_or_404(base,pk=ident)
        if request.GET.get('edit'):
            form=PromotionForm(instance=source,user=request.user)
        else:
            initial=forms.models.model_to_dict(source,fields=PromotionForm.Meta.fields)
            initial.update(code='',is_active=False,starts_at=now,ends_at=now+timedelta(days=30))
            form=PromotionForm(initial=initial,user=request.user)
    elif request.GET.get('new'):
        form=PromotionForm(user=request.user,initial={'starts_at':now,'ends_at':now+timedelta(days=30),'is_active':False,'per_customer_limit':1,'minimum_subtotal':1500})
        if request.GET.get('flash') == '1':
            form.initial.update(is_flash=True, show_on_home=True, discount_type='percent', eligibility='all', per_customer_limit=None, minimum_subtotal=0, ends_at=now+timedelta(hours=12))
    active=Q(is_active=True,starts_at__lte=now,ends_at__gt=now)
    status=request.GET.get('status','all')
    query=request.GET.get('q','').strip()[:100]
    filters={'active':active,'scheduled':Q(is_active=True,starts_at__gt=now),'paused':Q(is_active=False),'expired':Q(is_active=True,ends_at__lte=now)}
    listing=base.filter(filters[status]) if status in filters else base
    if query: listing=listing.filter(code__icontains=query)
    orders=OnlineOrder.objects.filter(promotion__isnull=False)
    committed=orders.exclude(status__in=[OnlineOrder.CANCELLED,OnlineOrder.EXPIRED])
    delivered=orders.filter(status=OnlineOrder.DELIVERED)
    totals=delivered.aggregate(spent=Sum('promo_discount',default=Decimal('0')), revenue=Sum(F('subtotal')-F('promo_discount'),default=Decimal('0')))
    page=Paginator(stats(listing).order_by('-id'),15).get_page(request.GET.get('page'))
    for p in page:
        if p.is_flash:
            from api.services.flash_sales import cost_warnings
            p.cost_warnings = cost_warnings(p)
        p.state='Paused' if not p.is_active else 'Scheduled' if now<p.starts_at else 'Expired' if now>=p.ends_at else 'Active'
    history=None; history_promo=None
    if request.GET.get('history'):
        ident=request.GET['history']
        if not ident.isdigit(): raise Http404('Invalid promotion')
        history_promo=get_object_or_404(base,pk=ident)
        history=Paginator(history_promo.orders.order_by('-created_at'),25).get_page(request.GET.get('hp'))
    return render(request,'api/online_promotion_dashboard.html',{'form':form,'page_obj':page,'status':status,'q':query,'active_count':base.filter(active).count(),'used_count':committed.count(),'totals':totals,'history':history,'history_promo':history_promo})
