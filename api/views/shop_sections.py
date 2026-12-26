"""Public category pages for the RayNoor shop, using existing POS stock and prices."""
from dataclasses import dataclass
import re

from django.http import Http404
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_safe

from api.models.egg_pos import RetailProductCategory
from api.models.online_shop import OnlineDeliveryZone, OnlineOffer
from api.services.aggregate_traffic import measure_page
from api.services.flash_sales import catalogue
from api.services.online_shop import free_available
from api.views.online_shop import _context


@dataclass(frozen=True)
class Section:
    code: str
    slug: str
    label: str
    heading: str
    intro: str
    guide: str

    @property
    def guide_title(self):
        return {'ghee': 'Which jar size suits your kitchen?', 'egg': 'A dozen or a tray?',
                'honey': 'What does Beri mean?', 'spices': 'Flakes or powder?',
                'butter': 'Choosing your butter'}.get(self.code, '')

    @property
    def url(self):
        return reverse('raynoor_section', kwargs={'slug': self.slug})


# Keep existing category codes stable even if a display name changes in the POS.
_COPY = {
    'ghee': ('desi-ghee', 'Cow & Buffalo Desi Ghee in Lahore',
             'Compare prices for 500g and 1kg jars of RayNoor cow and buffalo desi ghee. Order online for delivery in Lahore.',
             'Choose a 500g jar to try one variety, or buy one of each to compare cow and buffalo ghee. For daily cooking, compare the price of a 1kg jar with two 500g jars of the same type.'),
    'egg': ('eggs', 'Farm-Fresh Eggs in Lahore',
            'Shop fresh eggs by the dozen or in trays of 30. Check pack prices and availability for delivery in Lahore.',
            'A dozen covers six two-egg breakfasts. For a larger household, a tray of 30 covers fifteen. Check the product page for egg size and pack details.'),
    'honey': ('honey', 'Sidr (Beri) Honey in Lahore',
              'Explore RayNoor Sidr honey, also known as Beri honey. Check the jar size and price and order online for delivery in Lahore.',
              'Beri is the local name for the Sidr tree. Bees collect nectar from its flowers to make this honey. A 250g jar gives you about 25 servings if you use 10g at a time.'),
    'spices': ('spices', 'Spices & Chilli Flakes in Lahore',
               'Shop RayNoor spices for Lahore delivery. Compare pouch weights and check the current price before you order.',
               'Sprinkle chilli flakes over pizza or stir them into hot oil for a daal tarka. Use finely ground chilli powder when you want the heat to blend into a smooth masala.'),
    'butter': ('butter', 'Butter Delivery in Lahore',
               'Browse RayNoor butter, check the pack size and see which varieties are available for Lahore delivery.',
               'Use unsalted butter when you want to control the salt in a recipe. For garlic bread, choose a seasoned butter and spread it on sliced bread before toasting.'),
}


def section_for(code, name=None):
    if not re.fullmatch('[a-zA-Z0-9_-]+', code):
        return None
    label = name or code.replace('-', ' ').replace('_', ' ').title()
    if code in _COPY:
        slug, heading, intro, guide = _COPY[code]
    else:
        slug = 'category-' + code
        heading = f'{label} in Lahore'
        intro = f'Shop RayNoor {label.lower()} for delivery in Lahore. Compare pack sizes, prices and availability.'
        guide = ''
    return Section(code, slug, label, heading, intro, guide)


def published_sections():
    codes = set(OnlineOffer.objects.filter(is_active=True, product__is_active=True)
                .order_by().values_list('product__category', flat=True).distinct())
    labels = dict(RetailProductCategory.options())
    sections = {}
    for code in sorted(codes, key=lambda c: (labels.get(c, c).lower(), c)):
        item = section_for(code, labels.get(code))
        if item:
            sections[code] = item
    return sections


@require_safe
@measure_page('store')
def category_page(request, slug):
    sections = published_sections()
    section = next((s for s in sections.values() if s.slug == slug), None)
    if not section:
        raise Http404('Category not found')
    offers = (OnlineOffer.objects.filter(is_active=True, product__is_active=True,
                                         product__category=section.code)
              .select_related('product__retail_packing_recipe__primary_packaging_material')
              .defer('photo_data').order_by('sort_order', 'id'))
    rows = [{'offer': offer, 'stock_packs': min(24, free_available(offer.product_id) // offer.pack_size)}
            for offer in offers]
    if not rows:
        raise Http404('Category not found')
    return render(request, 'api/online_storefront.html', {
        **_context(request), **catalogue(rows), 'products': rows,
        'section': section, 'sections': sections,
        'zones_active': OnlineDeliveryZone.objects.filter(is_active=True).exists(),
    })
