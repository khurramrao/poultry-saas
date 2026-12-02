from django.db import migrations, models


def seed(apps, schema_editor):
    Category = apps.get_model('api', 'RetailProductCategory')
    Product = apps.get_model('api', 'EggPOSProduct')
    db = schema_editor.connection.alias
    choices = {'egg': 'Eggs', 'ghee': 'Desi Ghee', 'honey': 'Honey', 'spices': 'Spices', 'butter': 'Butter', 'oils': 'Natural Oils', 'flour': 'Flour & Grains'}
    for code in Product.objects.using(db).values_list('category', flat=True).distinct():
        choices.setdefault(code, code)
    for code, name in choices.items():
        Category.objects.using(db).get_or_create(code=code, defaults={'name': name})


class Migration(migrations.Migration):
    dependencies = [('api', '0110_packing_material_usage')]
    operations = [
        migrations.CreateModel(name='RetailProductCategory', fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('code', models.SlugField(max_length=40, unique=True)),
            ('name', models.CharField(max_length=80, unique=True)),
            ('is_active', models.BooleanField(default=True)),
        ], options={'ordering': ['name'], 'verbose_name_plural': 'Retail product categories'}),
        migrations.AlterField(model_name='eggposproduct', name='category', field=models.CharField(db_index=True, default='egg', max_length=40)),
        migrations.RunPython(seed, migrations.RunPython.noop),
    ]
