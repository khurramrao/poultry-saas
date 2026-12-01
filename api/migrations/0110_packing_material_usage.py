from django.db import migrations, models

class Migration(migrations.Migration):
    dependencies = [('api', '0109_commission_salary_transfer')]
    operations = [migrations.AddField(model_name='retailpackingrun', name='material_usage', field=models.JSONField(default=list, blank=True))]
