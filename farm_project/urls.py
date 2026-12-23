"""
URL configuration for farm_project project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.0/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""

from django.contrib import admin
from django.urls import path, include
from django.views.generic import TemplateView
from django.contrib.auth import views as auth_views
from api.views.auth import FarmLoginView
from api.views.home import home
from api.views import public_pages, customer_invoice
from api import public_urls

from django.conf import settings
from django.conf.urls.static import static


urlpatterns = [
    *public_urls.legacy_urlpatterns,
    path('invoice/view/<str:token>/', customer_invoice.customer_invoice, name='raynoor_customer_invoice'),
    path('admin/', admin.site.urls),
    path('', home, name='home'),
    path('farm/', TemplateView.as_view(template_name='api/farm_original.html'), name='raynoor_farm_original'),
    path('goats-qurbani/', public_pages.goats_qurbani, name='raynoor_goats_public'),
    path('poultry-eggs/', public_pages.poultry_eggs, name='raynoor_poultry_public'),
    path('smart-farming/', public_pages.smart_farming, name='raynoor_technology_public'),
    path('investor-participation/', public_pages.investor_participation, name='raynoor_investors_public'),
    path('about-raynoor/', public_pages.about_raynoor, name='raynoor_about_public'),
    path('api/', include('api.urls')),
    path('staff/login/', FarmLoginView.as_view(extra_context={'portal_title': 'Staff Portal'}), name='raynoor_staff_portal'),
    path('investor/login/', FarmLoginView.as_view(extra_context={'portal_title': 'Investor Login'}), name='raynoor_investor_portal'),
    path('login/', FarmLoginView.as_view(), name='login'),
    path('logout/', auth_views.LogoutView.as_view(), name='logout'),
]

urlpatterns += public_urls.urlpatterns

urlpatterns += static(settings.STATIC_URL, document_root=settings.BASE_DIR / "static")

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)