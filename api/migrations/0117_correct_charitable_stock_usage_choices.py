from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('api', '0116_website_analytics')]
    operations = [
        migrations.AlterField(
            model_name='retailstockusage',
            name='purpose',
            field=models.CharField(max_length=20, choices=[('sampling', 'Customer sampling'), ('promotion', 'Influencer / promotional sampling'), ('quality', 'Quality testing'), ('development', 'Product development / consumed trials'), ('damage', 'Damaged stock / abnormal loss'), ('expired', 'Expired stock'), ('internal', 'Business internal consumption'), ('drawings', 'Owner personal consumption'), ('sadaqah', 'Sadaqah (business)'), ('donation', 'Charitable Donation (business)'), ('zakat', 'Zakat (business-borne)'), ('personal_sadaqah', 'Sadaqah (owner drawings)'), ('personal_donation', 'Charitable Donation (owner drawings)'), ('personal_zakat', 'Zakat (owner drawings)')]),
        ),
    ]
