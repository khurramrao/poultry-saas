from django.db import migrations, models
import django.db.models.deletion
import django.utils.timezone
from decimal import Decimal

class Migration(migrations.Migration):
    dependencies = [('api','0113_retail_stock_usage')]
    operations = [
        migrations.CreateModel(name='OnlinePromotion', fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('code', models.CharField(max_length=40, unique=True)),
            ('discount_type', models.CharField(max_length=10, choices=[('percent','Percentage'),('fixed','Fixed rupees')])),
            ('discount_value', models.DecimalField(max_digits=12, decimal_places=2)),
            ('starts_at', models.DateTimeField(default=django.utils.timezone.now)),
            ('ends_at', models.DateTimeField()),
            ('is_active', models.BooleanField(default=True)),
            ('minimum_subtotal', models.DecimalField(max_digits=12, decimal_places=2, default=0)),
            ('maximum_discount', models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)),
            ('per_customer_limit', models.PositiveIntegerField(null=True, blank=True, default=1, help_text='Blank means unlimited.')),
            ('customer_limit_period', models.CharField(max_length=10, choices=[('campaign','Entire campaign'),('daily','Calendar day'),('weekly','Calendar week (Monday–Sunday)'),('monthly','Calendar month')], default='campaign')),
            ('total_limit', models.PositiveIntegerField(null=True, blank=True, help_text='Blank means unlimited.')),
            ('budget', models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)),
            ('categories', models.ManyToManyField(to='api.retailproductcategory', blank=True)),
            ('products', models.ManyToManyField(to='api.eggposproduct', blank=True)),
            ('eligibility', models.CharField(max_length=12, choices=[('all','All customers'),('new','First delivered order'),('returning','Returning customers'),('selected','Selected phones')], default='all')),
            ('allowed_phones', models.TextField(blank=True, help_text='Comma-separated Pakistani mobile numbers; used for selected customers.')),
        ]),
        migrations.AddField(model_name='onlineorder', name='promotion', field=models.ForeignKey(to='api.onlinepromotion', null=True, blank=True, on_delete=django.db.models.deletion.PROTECT, related_name='orders')),
        migrations.AddField(model_name='onlineorder', name='promo_code', field=models.CharField(max_length=40, blank=True)),
        migrations.AddField(model_name='onlineorder', name='promo_discount', field=models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))),
    ]
