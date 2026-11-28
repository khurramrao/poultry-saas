"""Enable controlled public pre-bookings against the existing RayNoor register.

The previous supplier-return migration is 0102 in the shared project.
All existing products have prebooking_enabled=False until explicitly enabled.
"""
from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("api", "0102_supplier_purchase_returns"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name='onlineoffer',
            name='prebooking_enabled',
            field=models.BooleanField(default=False, help_text='Allow a customer to request this pack when fewer than one full pack is available.'),
        ),
        migrations.AlterField(
            model_name='eggposmanualprebooking',
            name='channel',
            field=models.CharField(max_length=20, choices=[
                ('tiktok','TikTok'), ('facebook','Facebook'), ('instagram','Instagram'),
                ('whatsapp','WhatsApp'), ('phone','Phone Call'), ('other','Other'), ('online','Online Store'),
            ]),
        ),
        migrations.AlterField(
            model_name='eggposmanualprebooking',
            name='reconfirmation_channel',
            field=models.CharField(max_length=20, blank=True, choices=[
                ('tiktok','TikTok'), ('facebook','Facebook'), ('instagram','Instagram'),
                ('whatsapp','WhatsApp'), ('phone','Phone Call'), ('other','Other'), ('online','Online Store'),
            ]),
        ),
        migrations.AlterField(
            model_name='eggposmanualprebooking',
            name='created_by',
            field=models.ForeignKey(
                to=settings.AUTH_USER_MODEL, on_delete=django.db.models.deletion.PROTECT,
                blank=True, null=True, related_name='egg_manual_prebookings_created',
            ),
        ),
        migrations.AlterField(
            model_name='eggposmanualprebookingevent',
            name='actor',
            field=models.ForeignKey(
                to=settings.AUTH_USER_MODEL, on_delete=django.db.models.deletion.PROTECT,
                blank=True, null=True, related_name='egg_manual_prebooking_events',
            ),
        ),
    ]
