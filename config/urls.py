from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path

admin.site.site_header = "Sistema da Clínica — Cadastros"
admin.site.site_title = "Sistema da Clínica"
admin.site.index_title = "Cadastros e configurações"

urlpatterns = [
    path("admin/", admin.site.urls),
    path("entrar/", auth_views.LoginView.as_view(), name="login"),
    path("sair/", auth_views.LogoutView.as_view(), name="logout"),
    path("", include("clinica.urls")),
]
