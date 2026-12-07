import re
from io import BytesIO
from django.http import FileResponse, HttpResponse
from django.shortcuts import render
from django.utils import timezone
from django.utils.cache import add_never_cache_headers
from django.views.decorators.http import require_safe
from api.models.customer_invoice_link import CustomerInvoiceLink
from api.services.customer_invoice_link import digest, identity, enabled
from api.services.invoice_sharing import invoice_data, render_invoice_pdf


def private(response):
    add_never_cache_headers(response)
    response['Referrer-Policy'] = 'no-referrer'
    response['X-Robots-Tag'] = 'noindex, nofollow, noarchive'
    response['X-Content-Type-Options'] = 'nosniff'
    response['Content-Security-Policy'] = "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
    return response


@require_safe
def customer_invoice(request, token):
    unavailable = lambda: private(HttpResponse('Invoice link unavailable or expired. Please request a new link from RayNoor.', status=404, content_type='text/plain'))
    if not enabled() or not re.fullmatch(r'[A-Za-z0-9_-]{43}', token):
        return unavailable()
    link = CustomerInvoiceLink.objects.filter(token_digest=digest(token), expires_at__gt=timezone.now(), sale__is_reversed=False).select_related('sale__customer', 'sale__online_order').prefetch_related('sale__items__product','sale__payments').first()
    if link is None:
        return unavailable()
    data = invoice_data(link.sale)
    if identity(link.sale, data) != link.identity_digest:
        return unavailable()
    # Public bearer page contains only the necessary customer-facing invoice details.
    data['phone'] = ''
    if request.GET.get('format') == 'pdf':
        return private(FileResponse(BytesIO(render_invoice_pdf(data)), as_attachment=True, filename=data['filename'], content_type='application/pdf'))
    return private(render(request, 'api/customer_invoice.html', {'invoice': data, 'expires': link.expires_at}))
