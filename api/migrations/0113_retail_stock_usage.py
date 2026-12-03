import uuid
from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion
import django.utils.timezone


def seed_accounts(apps, schema_editor):
    Account = apps.get_model('api', 'ChartOfAccount')
    for code, name in [('6366','Product Sampling & Promotional Expense'), ('6367','Quality Control Expense'), ('6368','Product Development Expense')]:
        row, created = Account.objects.using(schema_editor.connection.alias).get_or_create(
            code=code, defaults={'name':name,'account_type':'expense','normal_balance':'debit','is_system':True})
        if not created and (row.name != name or row.account_type != 'expense' or row.normal_balance != 'debit' or not row.is_active):
            raise RuntimeError(f'Account {code} already has another purpose. Review the chart of accounts before migrating.')


class Migration(migrations.Migration):
    dependencies = [('api','0112_material_receipt_reversal'), migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations = [
        migrations.CreateModel(name='RetailStockUsage', fields=[
            ('id',models.BigAutoField(auto_created=True,primary_key=True,serialize=False,verbose_name='ID')),
            ('token',models.UUIDField(default=uuid.uuid4,editable=False,unique=True)),
            ('usage_date',models.DateField(default=django.utils.timezone.localdate)),
            ('purpose',models.CharField(max_length=20,choices=[('sampling','Customer sampling'),('promotion','Influencer / promotional sampling'),('quality','Quality testing'),('development','Product development / consumed trials'),('damage','Damaged stock / abnormal loss'),('expired','Expired stock'),('internal','Business internal consumption'),('drawings','Owner personal consumption')])),
            ('quantity',models.DecimalField(max_digits=15,decimal_places=3)),
            ('unit',models.CharField(max_length=8)),
            ('total_cost',models.DecimalField(max_digits=16,decimal_places=2)),
            ('debit_code',models.CharField(max_length=12)),('credit_code',models.CharField(max_length=12)),
            ('notes',models.CharField(max_length=500)),('created_at',models.DateTimeField(auto_now_add=True)),
            ('reversed_at',models.DateTimeField(null=True,blank=True)),('reversal_reason',models.CharField(max_length=500,blank=True)),
            ('material',models.ForeignKey(to='api.retailinputmaterial',on_delete=django.db.models.deletion.PROTECT,null=True,blank=True,related_name='stock_usages')),
            ('product',models.ForeignKey(to='api.eggposproduct',on_delete=django.db.models.deletion.PROTECT,null=True,blank=True,related_name='stock_usages')),
            ('created_by',models.ForeignKey(to=settings.AUTH_USER_MODEL,on_delete=django.db.models.deletion.PROTECT,related_name='retail_stock_usages')),
            ('reversed_by',models.ForeignKey(to=settings.AUTH_USER_MODEL,on_delete=django.db.models.deletion.PROTECT,null=True,blank=True,related_name='reversed_retail_stock_usages')),
        ], options={'ordering':('-usage_date','-id'),'constraints':[models.CheckConstraint(condition=(models.Q(material__isnull=False,product__isnull=True)|models.Q(material__isnull=True,product__isnull=False)),name='rn_usage_one_stock_type')]}),
        migrations.CreateModel(name='RetailStockUsageAllocation', fields=[
            ('id',models.BigAutoField(auto_created=True,primary_key=True,serialize=False,verbose_name='ID')),
            ('quantity',models.DecimalField(max_digits=15,decimal_places=3)),('cost',models.DecimalField(max_digits=16,decimal_places=2)),
            ('usage',models.ForeignKey(to='api.retailstockusage',on_delete=django.db.models.deletion.PROTECT,related_name='allocations')),
            ('material_lot',models.ForeignKey(to='api.retailinputlot',on_delete=django.db.models.deletion.PROTECT,null=True,blank=True,related_name='stock_usage_allocations')),
            ('finished_lot',models.ForeignKey(to='api.eggposinventorylot',on_delete=django.db.models.deletion.PROTECT,null=True,blank=True,related_name='stock_usage_allocations')),
        ], options={'constraints':[models.CheckConstraint(condition=(models.Q(material_lot__isnull=False,finished_lot__isnull=True)|models.Q(material_lot__isnull=True,finished_lot__isnull=False)),name='rn_usage_allocation_one_lot')]}),
        migrations.RunPython(seed_accounts, migrations.RunPython.noop),
    ]
