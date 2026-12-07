from django.db import models


class CustomerInvoiceLink(models.Model):
    sale = models.OneToOneField('api.EggPOSSale', on_delete=models.CASCADE, related_name='customer_invoice_link')
    token_digest = models.CharField(max_length=64, unique=True)
    identity_digest = models.CharField(max_length=64)
    expires_at = models.DateTimeField()
