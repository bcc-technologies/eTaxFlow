from django.contrib import admin
from django.urls import reverse
from django.utils.html import format_html

from .models import Contact


@admin.register(Contact)
class ContactAdmin(admin.ModelAdmin):
    list_display = (
        "commercial_name",
        "legal_name",
        "contact_type",
        "rnc_or_id",
        "email",
        "is_active",
        "created_at",
        "edit_link",
    )
    list_per_page = 50
    search_fields = ("legal_name", "commercial_name", "rnc_or_id")
    list_filter = ("contact_type", "is_active")

    @admin.display(description="Editar")
    def edit_link(self, obj):
        url = reverse("admin:contacts_contact_change", args=[obj.pk])
        return format_html('<a class="button" href="{}">Editar</a>', url)
