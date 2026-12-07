from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion as deletion

class Migration(migrations.Migration):
    dependencies = [('api', '0119_customer_invoice_link'), migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations = [
        migrations.AddField(model_name='onlineretailaccount', name='verified_email', field=models.EmailField(blank=True, max_length=254, null=True, unique=True)),
        migrations.AddField(model_name='onlineretailaccount', name='google_subject', field=models.CharField(blank=True, max_length=255, null=True, unique=True)),
        migrations.CreateModel(name='OnlineSavedAddress', fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('label', models.CharField(max_length=40)), ('address', models.CharField(max_length=500)),
            ('account', models.ForeignKey(on_delete=deletion.CASCADE, related_name='addresses', to='api.onlineretailaccount')),
            ('zone', models.ForeignKey(on_delete=deletion.PROTECT, to='api.onlinedeliveryzone')),
        ]),
        migrations.CreateModel(name='OnlineInvoiceAccess', fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('approved_at', models.DateTimeField(auto_now_add=True)),
            ('account', models.ForeignKey(on_delete=deletion.CASCADE, related_name='invoice_access', to='api.onlineretailaccount')),
            ('sale', models.OneToOneField(on_delete=deletion.CASCADE, to='api.eggpossale')),
            ('approved_by', models.ForeignKey(on_delete=deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
        ]),
    ]
