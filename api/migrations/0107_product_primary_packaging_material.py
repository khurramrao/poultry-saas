# RayNoor simple product packaging AND label selectors, based on applied 0106.
import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('api', '0106_retailinputmaterial_and_more')]

    operations = [
        migrations.AddField(
            model_name='retailinputmaterial',
            name='packaging_role',
            field=models.CharField(
                max_length=16, default='container',
                choices=[('container', 'Jar / Pouch (cap included)'), ('label', 'Label / Sticker')],
                help_text='Used only for packaging. One complete jar includes its cap.',
            ),
        ),
        migrations.AddField(
            model_name='retailpackingrecipe',
            name='primary_packaging_material',
            field=models.ForeignKey(
                to='api.retailinputmaterial',
                null=True, blank=True,
                related_name='primary_container_recipes',
                on_delete=django.db.models.deletion.PROTECT,
                help_text='One shared jar-with-cap or pouch inventory SKU; selected on the product master.',
            ),
        ),
        migrations.AddField(
            model_name='retailpackingrecipe',
            name='primary_label_material',
            field=models.ForeignKey(
                to='api.retailinputmaterial', null=True, blank=True,
                related_name='primary_label_recipes',
                on_delete=django.db.models.deletion.PROTECT,
                help_text='One shared label/sticker SKU per finished unit, if required.',
            ),
        ),
    ]
