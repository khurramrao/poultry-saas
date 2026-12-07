from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [('api', '0118_online_traffic_daily')]
    operations = [migrations.CreateModel(name='CustomerInvoiceLink', fields=[
        ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
        ('token_digest', models.CharField(max_length=64, unique=True)),
        ('identity_digest', models.CharField(max_length=64)),
        ('expires_at', models.DateTimeField()),
        ('sale', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name='customer_invoice_link', to='api.eggpossale')),
    ])]
