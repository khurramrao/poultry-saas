from django.db import migrations, models


def seed_accounts(apps, schema_editor):
    Account = apps.get_model('api', 'ChartOfAccount')
    for code, name in [('6400', 'Sadaqah Expense'), ('6410', 'Charitable Donations Expense'), ('6420', 'Zakat Expense')]:
        account, created = Account.objects.using(schema_editor.connection.alias).get_or_create(code=code, defaults={'name': name, 'account_type': 'expense', 'normal_balance': 'debit', 'is_system': True})
        if not created and (account.name != name or account.account_type != 'expense' or account.normal_balance != 'debit' or not account.is_active):
            raise RuntimeError(f'Account {code} already has another purpose; review before migrating.')


class Migration(migrations.Migration):
    dependencies = [('api', '0114_online_promotions')]
    operations = [
        migrations.AlterField(model_name='eggposadminexpense', name='category', field=models.CharField(max_length=24, choices=[('rent', 'Office / Shop Rent'), ('utilities', 'Electricity / Utilities'), ('internet', 'Internet / Phone'), ('stationery', 'Stationery / Printing'), ('supplies', 'Office Consumables'), ('packing_material', 'Packing Material'), ('repair', 'Repairs & Maintenance'), ('marketing', 'Marketing / Advertising'), ('social_media_marketing', 'Social Media Marketing'), ('delivery', 'Customer Delivery / Courier Charges'), ('stock_transport', 'Stock Transport Charges'), ('professional', 'Professional / Admin Fees'), ('equipment', 'Equipment (Fixed Asset)'), ('other', 'Other General Expense'), ('sadaqah', 'Sadaqah (business)'), ('donation', 'Charitable Donation (business)'), ('zakat', 'Zakat (business-borne)'), ('personal_sadaqah', 'Sadaqah (owner drawings)'), ('personal_donation', 'Charitable Donation (owner drawings)'), ('personal_zakat', 'Zakat (owner drawings)')])),
        migrations.AlterField(model_name='retailstockusage', name='purpose', field=models.CharField(max_length=20, choices=[('sampling', 'Customer sampling'), ('promotion', 'Influencer / promotional sampling'), ('quality', 'Quality testing'), ('development', 'Product development / consumed trials'), ('damage', 'Damaged stock / abnormal loss'), ('expired', 'Expired stock'), ('internal', 'Business internal consumption'), ('drawings', 'Owner personal consumption')])),
        migrations.RunPython(seed_accounts, migrations.RunPython.noop),
    ]
