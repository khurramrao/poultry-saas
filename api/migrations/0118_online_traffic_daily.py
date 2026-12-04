from django.db import migrations, models

class Migration(migrations.Migration):
    dependencies = [('api', '0117_correct_charitable_stock_usage_choices')]
    operations = [migrations.CreateModel(name='OnlineTrafficDaily', fields=[
        ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
        ('day', models.DateField()), ('event', models.CharField(max_length=16)),
        ('source', models.CharField(max_length=24)), ('offer_key', models.PositiveBigIntegerField(default=0)),
        ('count', models.PositiveBigIntegerField(default=0)),
    ], options={'constraints': [models.UniqueConstraint(fields=('day','event','source','offer_key'), name='rn_traffic_daily_unique')]})]
