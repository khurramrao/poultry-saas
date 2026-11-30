from django.db import migrations, models
import django.db.models.deletion

class Migration(migrations.Migration):
    dependencies = [("api", "0107_product_primary_packaging_material")]
    operations = [migrations.AddField(
        model_name="eggpossupplierpayment", name="material_purchase",
        field=models.ForeignKey(to="api.retailinputlot", null=True, blank=True,
            related_name="supplier_payments", on_delete=django.db.models.deletion.PROTECT),
    )]
