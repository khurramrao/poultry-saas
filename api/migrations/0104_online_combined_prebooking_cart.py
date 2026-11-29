"""Add structured one-delivery quotation and offer traceability to pre-bookings.

Additive nullable fields: all historical and manually created records remain valid.
"""
from django.db import migrations, models
import django.db.models.deletion

class Migration(migrations.Migration):
    dependencies = [('api', '0103_online_shop_prebooking')]
    operations = [
        migrations.AddField(
            model_name='eggposmanualprebooking', name='online_delivery_address',
            field=models.TextField(blank=True, default=''),
        ),
        migrations.AddField(
            model_name='eggposmanualprebooking', name='online_delivery_zone',
            field=models.ForeignKey(to='api.onlinedeliveryzone', null=True, blank=True,
                related_name='online_prebooking_requests', on_delete=django.db.models.deletion.SET_NULL),
        ),
        migrations.AddField(
            model_name='eggposmanualprebooking', name='online_delivery_fee_quote',
            field=models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True),
        ),
        migrations.AddField(
            model_name='eggposmanualprebookingline', name='online_offer',
            field=models.ForeignKey(to='api.onlineoffer', null=True, blank=True,
                related_name='prebooking_lines', on_delete=django.db.models.deletion.SET_NULL),
        ),
    ]
