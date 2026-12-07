from django.db import migrations, models

class Migration(migrations.Migration):
    dependencies = [('api', '0121_optional_customer_phone')]
    operations = [
        migrations.AddField(model_name='onlinepromotion', name='is_flash', field=models.BooleanField(default=False, verbose_name='Public flash sale (automatic)')),
        migrations.AddField(model_name='onlinepromotion', name='show_on_home', field=models.BooleanField(default=True, help_text='Show a homepage banner for an active flash sale.')),
        migrations.AddField(model_name='onlinepromotion', name='flash_pack_limit', field=models.PositiveIntegerField(null=True, blank=True, help_text='Maximum discounted packs across the campaign; blank means unlimited.')),
        migrations.AddField(model_name='onlineorder', name='flash_packs', field=models.PositiveIntegerField(default=0, help_text='Snapshot of packs discounted by the public flash sale.')),
    ]
