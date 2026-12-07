from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("api", "0120_customer_accounts")]
    operations = [
        migrations.AlterField(model_name="onlineretailaccount", name="phone", field=models.CharField(max_length=15, unique=True, null=True, blank=True)),
    ]
