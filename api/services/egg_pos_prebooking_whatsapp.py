"""Short WhatsApp click-to-chat receipts for RayNoor manual pre-bookings.

Only prepares an outgoing draft. It never sends, invoices or reserves stock.
Supports pre-0091 deployments without quotation/delivery-time fields.
"""
from decimal import Decimal, InvalidOperation
from urllib.parse import quote


def _single_line(value):
    """Prevent untrusted input from injecting extra WhatsApp message lines."""
    return " ".join(str(value or "").split())


def normalize_whatsapp_number(value):
    digits = "".join(c for c in str(value or "") if "0" <= c <= "9")
    if digits.startswith("0092"):
        digits = digits[2:]
    if digits.startswith("03") and len(digits) == 11:
        digits = "92" + digits[1:]
    elif len(digits) == 10 and digits.startswith("3"):
        digits = "92" + digits
    if digits.startswith("0") or not (11 <= len(digits) <= 15):
        return ""
    return digits


def _money(value):
    try:
        amount = Decimal(str(value))
        if not amount.is_finite():
            return None
        text = f"{amount:,.2f}"
        return "Rs " + (text[:-3] if text.endswith(".00") else text)
    except (InvalidOperation, TypeError, ValueError):
        return None


def _line_label(line, index, partially_priced=False):
    qty = int(line.quantity)
    units = {
        "egg": ("egg", "eggs"), "pack6": ("6-egg pack", "6-egg packs"),
        "dozen": ("dozen", "dozen"), "tray": ("tray", "trays"),
        "jar": ("jar", "jars"),
    }
    singular, plural = units.get(line.unit, (line.unit, line.unit))
    if line.unit == "jar":
        singular = getattr(line.product, "retail_pack_noun", "jar")
        plural = {"pouch": "pouches", "box": "boxes"}.get(singular, singular + "s")
    product_name = _single_line(getattr(line.product, "name", "Eggs"))
    text = f"*{index}. {product_name}*\n{qty} {singular if qty == 1 else plural}"
    if getattr(line.product, "is_egg", line.unit != "jar"):
        text += f" ({line.eggs_count} eggs)"
    elif line.unit != "jar":
        text += " (please reconfirm unit)"
    amount = getattr(line, "quoted_unit_price", None)
    if amount is not None:
        rate = _money(amount)
        if rate is not None:
            text += f" × {rate} per {singular}"
            line_total = getattr(line, "quoted_line_total", None)
            if line_total is None:
                line_total = Decimal(str(amount)) * qty
            formatted_total = _money(line_total)
            if formatted_total is not None:
                text += f"\n*Amount: {formatted_total}*"
    elif partially_priced:
        text += " | Rate not set"
    return text


def _status_content(status):
    if status == "awaiting_stock":
        return ("Your Pre-Booking Confirmation", "Awaiting stock",
                "Receipt only; your order is not yet confirmed. "
                "We'll update you after checking stock and delivery.", "Send Booking Receipt")
    if status == "contact_customer":
        return ("Pre-Booking Stock Update", "Stock reported available - awaiting your reply",
                "Please reply to confirm that you still want this booking.", "Request Confirmation")
    if status == "confirmed":
        return ("Your Pre-Booking Is Confirmed", "Customer reconfirmed",
                "Thank you for confirming. We'll coordinate delivery with you.", "Send Confirmation")
    return ("Thank You for Your Pre-Booking", "Processed",
            "Thank you for your order.", "Send Follow-Up")


def build_prebooking_whatsapp(booking):
    if booking.status == "cancelled":
        return None
    number = normalize_whatsapp_number(booking.customer_phone)
    if not number:
        return None
    lines = list(booking.lines.all())
    if not lines:
        return None
    heading, status, explanation, label = _status_content(booking.status)
    website = getattr(booking, 'channel', None) == 'online'
    if website:
        # Online requests are not confirmed orders until staff explicitly reconfirm them.
        if booking.status == 'confirmed':
            heading, label = 'Your RayNoor Booking Confirmation', 'Send Booking Confirmation'
        else:
            heading, label = 'Your RayNoor Pre-Booking Details', 'Send Pre-Booking Details'
    prices = [getattr(line, "quoted_unit_price", None) for line in lines]
    partially_priced = any(price is not None for price in prices) and any(price is None for price in prices)

    total_label = getattr(booking, "total_items_display", None)
    if not total_label:
        egg_count = sum(getattr(line, "eggs_count", 0) for line in lines)
        jar_count = sum(int(line.quantity) for line in lines if line.unit == "jar")
        summary = ([f"{egg_count} eggs"] if egg_count else [])
        if jar_count:
            summary.append(f"{jar_count} {'jar' if jar_count == 1 else 'jars'}")
        total_label = " · ".join(summary) or "Please verify items"
    content = [
        "🌿 *RayNoor Organic Farms*",
        f"*{heading}*",
        "",
        f"Assalam-o-Alaikum {_single_line(booking.customer_name)},",
        "Thank you for choosing *RayNoor Organic Farms*!",
        f"*Booking Ref:* {_single_line(booking.booking_number)}",
        "",
        "📦 *YOUR ORDER*",
        "\n\n".join(_line_label(line, index, partially_priced)
                    for index, line in enumerate(lines, 1)),
        "",
        f"*Total:* {total_label}",
    ]

    # Only display a quote if saved in structured price fields, never inferred
    # from free-form notes or a product's current POS selling price.
    if any(p is not None for p in prices):
        if all(p is not None for p in prices):
            # Fallback is needed for pre-0091-shaped in-memory objects.
            total = getattr(booking, "quoted_items_total", None)
            if total is None:
                total = sum(Decimal(str(price)) * int(line.quantity)
                            for line, price in zip(lines, prices))
            money_total = _money(total)
            if money_total:
                if getattr(booking, "online_delivery_fee_quote", None) is not None:
                    content.append(f"*Quoted Items Total:* {money_total}")
                else:
                    content.append(f"*Quoted Items Total:* {money_total} (delivery charges extra, if any)")
        else:
            content.append("*Quoted Items Total:* Not finalized (some rates missing)")

    fee = getattr(booking, "online_delivery_fee_quote", None)
    if fee is not None:
        content.append(f"*One Delivery Fee (tentative):* {_money(fee)}")
        total = getattr(booking, "quoted_items_total", None)
        if total is not None:
            content.append(f"*Combined Quote:* {_money(Decimal(total) + Decimal(fee))}")
        content.append("Available items will wait with pre-booked items; nothing is reserved yet.")
    content.extend(["", "🚚 *DELIVERY DETAILS*"])
    if getattr(booking, "expected_date", None):
        date_label = '*Agreed Delivery Date:*' if website else '*Requested Date:*'
        suffix = '' if website else ' (tentative)'
        content.append(f"{date_label} {booking.expected_date.strftime('%d %b %Y')}{suffix}")
    window = getattr(booking, "delivery_window_display", "") or ""
    if window:
        time_label = '*Agreed Delivery Window:*' if website else '*Preferred Delivery Time:*'
        suffix = '' if website else ' (tentative)'
        content.append(f"{time_label} {_single_line(window)}{suffix}")
    if getattr(booking, "delivery_area", ""):
        content.append(f"*Delivery Area:* {_single_line(booking.delivery_area)}")
    if getattr(booking, "online_delivery_address", ""):
        content.append(f"*Requested Address:* {_single_line(booking.online_delivery_address)}")
    content.extend([
        "",
        f"*Status:* {status}",
        explanation,
        *( ["The delivery schedule was discussed with our team; final dispatch remains subject to stock availability and confirmation."]
           if website and booking.status != 'confirmed' else [] ),
        "For changes, please reply to this WhatsApp message.",
        "We look forward to serving you! 💚",
    ])
    message = "\n".join(content)
    return {
        "url": f"https://wa.me/{number}?text={quote(message, safe='')}",
        "label": label,
        "message": message,
        "number": number,
    }
