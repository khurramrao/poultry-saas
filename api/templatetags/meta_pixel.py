from django import template
from api.services.meta_pixel import pixel_id

register = template.Library()
register.simple_tag(pixel_id, name='raynoor_meta_pixel_id')
