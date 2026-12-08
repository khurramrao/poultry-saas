from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('api', '0123_meta_purchase_event')]
    operations = [migrations.AddField(
        model_name='onlineoffer', name='meta_catalogue_enabled',
        field=models.BooleanField(default=False, help_text='Include this eligible non-egg listing in the public Meta product feed.'),
    )]
