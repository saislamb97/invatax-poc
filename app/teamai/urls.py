from django.contrib import admin
from django.urls import path, include
from django.conf import settings
from django.conf.urls.static import static
from drf_spectacular.views import (
    SpectacularAPIView, 
    SpectacularSwaggerView, 
    SpectacularRedocView
)

urlpatterns = [
    path('admin/', admin.site.urls),
    path('accounts/', include('allauth.urls')),
    path("saml2/", include("djangosaml2.urls")), 

    path('', include('core.urls', namespace='core')),
    path('user/', include('user.urls', namespace='user')),
    path('agent/', include('agent.urls', namespace='agent')),
    path('memory/', include('memory.urls', namespace='memory')),
    path("mcp/", include('mcp.urls', namespace='mcp')),
    path("billing/", include('billing.urls', namespace='billing')),
    path("analysis/", include('analysis.urls', namespace='analysis')),
    path('api/', include('api.urls', namespace='api')),
    path('notify/', include('notify.urls', namespace='notify')),
    
    path('api/schema/', SpectacularAPIView.as_view(), name='schema'),
    path('api/schema/swagger-ui/', SpectacularSwaggerView.as_view(url_name='schema'), name='swagger-ui'),
    path('api/schema/redoc/', SpectacularRedocView.as_view(url_name='schema'), name='redoc'),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)