from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion

class Migration(migrations.Migration):
    dependencies = [('api', '0111_retail_product_categories'), migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations = [
        migrations.AddField(model_name='retailinputlot', name='reversed_at', field=models.DateTimeField(null=True, blank=True)),
        migrations.AddField(model_name='retailinputlot', name='reversed_by', field=models.ForeignKey(null=True, blank=True, on_delete=django.db.models.deletion.PROTECT, related_name='reversed_material_receipts', to=settings.AUTH_USER_MODEL)),
        migrations.AddField(model_name='retailinputlot', name='reversal_reason', field=models.CharField(max_length=500, blank=True)),
    ]
