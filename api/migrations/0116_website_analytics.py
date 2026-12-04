from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [('api', '0115_charitable_contributions')]
    operations = [
        migrations.AddField(model_name='onlineorder', name='marketing_source', field=models.CharField(max_length=24, blank=True, default='')),
        migrations.AddField(model_name='onlineorder', name='marketing_campaign', field=models.CharField(max_length=64, blank=True, default='')),
        migrations.CreateModel(name='OnlineMarketingLink', fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('name', models.CharField(max_length=100)), ('source', models.CharField(max_length=24)),
            ('campaign', models.CharField(max_length=64, blank=True)), ('content', models.CharField(max_length=64, blank=True)),
            ('created_at', models.DateTimeField(auto_now_add=True)),
            ('offer', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, to='api.onlineoffer')),
        ], options={'ordering': ('-id',)}),
    ]
