"""Customer-facing invoice data, WhatsApp message and on-demand PDF (no writes)."""
import re
from io import BytesIO
from urllib.parse import urlencode, quote
from xml.sax.saxutils import escape


def normalize_whatsapp_phone(value):
    """Pakistani mobile numbers or explicitly international E.164-style numbers."""
    raw = str(value or '').strip()
    if not re.fullmatch(r'\+?[0-9][0-9 ()-]*', raw):
        return ''
    digits = re.sub(r'[^0-9]', '', raw)
    international = raw.startswith('+') or digits.startswith('00')
    if digits.startswith('00'):
        digits = digits[2:]
    if re.fullmatch(r'03[0-9]{9}', digits) and not international:
        return '92' + digits[1:]
    if re.fullmatch(r'3[0-9]{9}', digits) and not international:
        return '92' + digits
    if digits.startswith('92'):
        return digits if re.fullmatch(r'923[0-9]{9}', digits) else ''
    return digits if international and re.fullmatch(r'[1-9][0-9]{7,14}', digits) else ''


def clean(value):
    return ' '.join(str(value or '').split())


def money(value):
    return f'Rs {value:,.2f}'


def invoice_data(sale):
    if sale.is_reversed:
        raise ValueError('Reversed invoices cannot be shared.')
    online = getattr(sale, 'online_order', None)
    customer = sale.customer
    name = clean(sale.customer_name or (online.customer_name if online else '') or getattr(customer, 'name', '')) or 'Customer'
    phone = clean(sale.customer_phone or (online.customer_phone if online else '') or getattr(customer, 'phone', ''))
    number = normalize_whatsapp_phone(phone)
    rows = [(clean(item.product.name), clean(item.display_sale_quantity),
             f'{money(item.unit_rate)} / {clean(item.sale_unit_short_label)}', money(item.line_total))
            for item in sale.items.all()]
    summary = [('Subtotal', money(sale.subtotal)), ('Discount', money(sale.discount_amount))]
    if online:
        summary.append(('Delivery charge', money(online.delivery_fee)))
    summary.append(('Total bill', money(sale.net_total)))
    if online and online.status == 'delivered':
        # POS receivable is from the courier until handover, NOT a second COD demand.
        if online.cod_settled_at or sale.balance_due == 0:
            summary.extend([('Payment recorded', money(sale.amount_paid)), ('Balance due', money(sale.balance_due))])
            note = 'Delivered. No additional COD collection requested.'
        else:
            summary.append(('Delivery status', 'Delivered'))
            note = 'COD settlement is pending with the delivery team. This invoice is not a request for an additional payment.'
    else:
        summary.extend([('Amount paid', money(sale.amount_paid)), ('Balance payable', money(sale.balance_due))])
        note = ('Paid in full.' if sale.balance_due == 0 else 'Payment status: ' + sale.payment_status_label + '.')
        if sale.credit_due_date and sale.balance_due > 0:
            note += ' Due date: ' + sale.credit_due_date.strftime('%d %b %Y') + '.'
    ref = clean(sale.sale_number) or f'Invoice-{sale.pk}'
    date = sale.sale_date.strftime('%d %b %Y')
    order_ref = clean(online.order_number) if online else ''
    lines = ['🌿 *RayNoor Organics | Sales Invoice*', '', f'Dear {name},',
             'Thank you for shopping with RayNoor.', '', f'*Invoice:* {ref}', f'*Date:* {date}']
    if order_ref:
        lines.append(f'*Online order:* {order_ref}')
    lines.extend(['', '*Your order*'])
    lines.extend(f'• {product}\n  {quantity} · {rate} — *{total}*' for product, quantity, rate, total in rows)
    lines.extend(['', '*Payment summary*'])
    # Avoid a redundant subtotal when no discount or delivery charge is shown.
    show_subtotal = bool(sale.discount_amount or (online and online.delivery_fee))
    lines.extend(f'*{label}:* {amount}' for label, amount in summary
                 if not (label == 'Discount' and not sale.discount_amount)
                 and not (label == 'Subtotal' and not show_subtotal))
    lines.extend(['', ('✅ *Paid in full.*' if note == 'Paid in full.' else note)])
    message = '\n'.join(lines + ['', 'Thank you for your trust in RayNoor. 💚'])
    chat_url = f'https://wa.me/{number}' if number else ''
    message_url = chat_url + '?' + urlencode({'text': message}, quote_via=quote) if chat_url else ''
    # Avoid browser URL length limits. Full text is always available to copy.
    if len(message_url) > 6000:
        message_url = ''
    return dict(name=name, phone=phone, number=number, reference=ref, date=date, order_ref=order_ref,
                rows=rows, summary=summary, note=note, message=message, chat_url=chat_url,
                message_url=message_url, filename=re.sub(r'[^A-Za-z0-9_.-]', '-', ref)[:80] + '.pdf')


def render_invoice_pdf(data):
    """Create an A4 customer PDF in memory, including only customer-facing fields."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
    buffer = BytesIO()
    green, gold, light = colors.HexColor('#173F32'), colors.HexColor('#9D6B17'), colors.HexColor('#F0F5F1')
    doc = SimpleDocTemplate(buffer, pagesize=A4, leftMargin=42, rightMargin=42, topMargin=42, bottomMargin=48,
                            title=data['reference'], author='RayNoor Organics')
    styles = getSampleStyleSheet()
    normal = ParagraphStyle('InvoiceText', parent=styles['Normal'], fontName='Helvetica', fontSize=10, leading=14, textColor=green)
    small = ParagraphStyle('InvoiceSmall', parent=normal, fontSize=9, leading=12)
    head = ParagraphStyle('InvoiceHead', parent=normal, fontName='Helvetica-Bold', fontSize=23, leading=28)
    white = ParagraphStyle('InvoiceWhite', parent=small, textColor=colors.white, fontName='Helvetica-Bold')
    bold = ParagraphStyle('InvoiceBold', parent=normal, fontName='Helvetica-Bold')
    def p(value, style=normal):
        return Paragraph(escape(str(value)), style)
    story = [p('RAYNOOR ORGANICS', head), p('CUSTOMER SALES INVOICE', bold), Spacer(1, 16),
             p(f"Invoice: {data['reference']}    |    Date: {data['date']}", bold)]
    if data['order_ref']:
        story.append(p('Online order: ' + data['order_ref']))
    story.extend([Spacer(1, 12), p('BILL TO', small), p(data['name'], bold)])
    if data['phone']:
        story.append(p('Phone: ' + data['phone']))
    story.append(Spacer(1, 18))
    rows = [[p(h, white) for h in ('Product', 'Quantity', 'Rate', 'Amount')]]
    rows.extend([[p(value, small) for value in row] for row in data['rows']])
    table = Table(rows, colWidths=[187, 90, 112, 106], repeatRows=1, hAlign='LEFT')
    table.setStyle(TableStyle([('BACKGROUND',(0,0),(-1,0),green), ('ROWBACKGROUNDS',(0,1),(-1,-1),[colors.white,light]),
                               ('VALIGN',(0,0),(-1,-1),'TOP'), ('TOPPADDING',(0,0),(-1,-1),8), ('BOTTOMPADDING',(0,0),(-1,-1),8),
                               ('LINEBELOW',(0,-1),(-1,-1),0.5,gold)]))
    story.extend([table, Spacer(1, 16)])
    totals = Table([[p(label, bold if label == 'Total bill' else normal), p(value, bold if label == 'Total bill' else normal)]
                    for label, value in data['summary']], colWidths=[180, 145], hAlign='RIGHT')
    totals.setStyle(TableStyle([('BACKGROUND',(0,0),(-1,-1),light), ('VALIGN',(0,0),(-1,-1),'TOP'),
                                ('TOPPADDING',(0,0),(-1,-1),6), ('BOTTOMPADDING',(0,0),(-1,-1),6)]))
    story.extend([totals, Spacer(1, 14), p(data['note'], bold), Spacer(1, 18),
                  p('Thank you for choosing RayNoor.', normal)])
    def footer(canvas, document):
        canvas.saveState()
        canvas.setStrokeColor(gold)
        canvas.line(42, 35, A4[0]-42, 35)
        canvas.setFont('Helvetica', 9)
        canvas.setFillColor(green)
        canvas.drawString(42, 22, 'raynoororganics.com')
        canvas.drawRightString(A4[0]-42, 22, f'Page {document.page}')
        canvas.restoreState()
    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return buffer.getvalue()
