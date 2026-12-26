"""Consistent preferred URLs, social previews and server-rendered Google metadata."""
import json

from django import template
from django.templatetags.static import static
from django.urls import reverse
from django.utils.safestring import mark_safe
from django.utils.text import Truncator

from api.templatetags.product_rich_text import plain_product_description
from api.views.shop_sections import published_sections, section_for

register = template.Library()


def absolute(path):
    from api.public_urls import public_origin
    if path.startswith(('https://', 'http://')):
        return path
    return public_origin() + '/' + path.lstrip('/')


@register.simple_tag(takes_context=True)
def shop_sections(context):
    return context.get('sections') or published_sections()


@register.simple_tag
def preferred_url(name):
    return absolute(reverse(name))


@register.simple_tag(takes_context=True)
def product_section(context):
    # The product view already verifies that the offer and POS item are published.
    product = context['offer'].product
    if not hasattr(product, '_search_section'):
        product._search_section = section_for(product.category, product.get_category_display())
    return product._search_section


@register.filter
def schema_json(value):
    # Raw text inside a script element must never include a literal HTML end tag.
    encoded = json.dumps(value, ensure_ascii=True, separators=(',', ':'), allow_nan=False)
    return mark_safe(encoded.translate({60: r'\u003C', 62: r'\u003E', 38: r'\u0026'}))


def breadcrumb(steps):
    return {'@type': 'BreadcrumbList', 'itemListElement': [
        {'@type': 'ListItem', 'position': n, 'name': name, 'item': url}
        for n, (name, url) in enumerate(steps, 1)]}


@register.inclusion_tag('api/includes/shop_meta.html', takes_context=True)
def shop_meta(context, kind):
    shop = absolute(reverse('raynoor_store'))
    home = absolute(reverse('home'))
    images, graph = [], []
    social_type = 'website'
    if kind == 'home':
        url = home
        title = 'RayNoor Organic Farms | Eggs, Desi Ghee & Honey in Lahore'
        description = 'Order farm-fresh eggs, cow and buffalo desi ghee, Sidr honey and spices from RayNoor Organic Farms for delivery in selected areas of Lahore.'
        images = [absolute(static('images/raynoor-home-hero.webp'))]
        graph = [
            {'@type': 'Organization', '@id': home+'#organization', 'name': 'RayNoor Organic Farms',
             'url': home, 'logo': absolute(static('images/RAYNOOR-2-LOGO.png'))},
            {'@type': 'WebSite', '@id': home+'#website', 'name': 'RayNoor Organic Farms',
             'url': home, 'publisher': {'@id': home+'#organization'}},
        ]
    elif kind == 'shop':
        section = context.get('section')
        url = absolute(section.url) if section else shop
        title = (section.heading + ' | RayNoor' if section else
                 'Shop Eggs, Desi Ghee, Honey & Spices in Lahore | RayNoor')
        description = (section.intro if section else
                       'Compare prices and pack sizes for RayNoor eggs, desi ghee, honey and spices. Check availability and order for delivery in selected Lahore areas.')
        if section:
            graph.append(breadcrumb([('Shop', shop), (section.label, url)]))
    else:
        offer = context['offer']
        section = context.get('parent_section')
        name = offer.title or offer.product.name
        url = absolute(reverse('raynoor_product_detail', kwargs={'offer_id': offer.pk}))
        title = offer.seo_title or name + ' | RayNoor Organic Farms Lahore'
        details = ' '.join(plain_product_description(offer.description).split())
        description = (offer.seo_description or Truncator(details).chars(155) or
                       f'Order {name} from RayNoor Organic Farms. Lahore delivery available.')
        if offer.has_photo:
            image = reverse('raynoor_offer_photo', kwargs={'offer_id': offer.pk})
            if offer.photo_updated_at:
                image += '?v=' + str(int(offer.photo_updated_at.timestamp()))
            images.append(absolute(image))
        images.extend(absolute(reverse('raynoor_offer_gallery_photo', kwargs={'photo_id': photo.pk}))
                      for photo in context.get('gallery', ()))
        steps = [('Shop', shop)]
        if section:
            steps.append((section.label, absolute(section.url)))
        graph.append(breadcrumb(steps + [(name, url)]))
        social_type = 'product'
        # A conditional flash preview is not a guaranteed purchase price.
        # Leave the offer out until a single public price is available.
        if images and context.get('zones_active') and not context.get('flash') and offer.price_per_pack > 0:
            availability = ('InStock' if context['stock_packs'] > 0 else
                            'PreOrder' if offer.prebooking_enabled else 'OutOfStock')
            graph.append({
                '@type': 'Product', '@id': url + '#product', 'url': url,
                'name': name, 'description': details or description, 'image': images,
                'brand': {'@type': 'Brand', 'name': 'RayNoor'},
                'offers': {'@type': 'Offer', 'url': url, 'priceCurrency': 'PKR',
                           'price': format(offer.price_per_pack, '.2f'),
                           'availability': 'https://schema.org/' + availability},
            })
    return {'url': url, 'social_type': social_type, 'title': title,
            'description': description, 'images': images,
            'schema': {'@context': 'https://schema.org', '@graph': graph} if graph else None}
