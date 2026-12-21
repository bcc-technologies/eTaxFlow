from django.contrib import admin

from .models import AuditEvent


@admin.register(AuditEvent)
class AuditEventAdmin(admin.ModelAdmin):
    list_display = ("event_type", "entity_type", "entity_id", "actor", "created_at")
    list_select_related = ("actor",)
    list_per_page = 50
    search_fields = ("event_type", "message")
    list_filter = ("event_type", "entity_type")
    readonly_fields = (
        "actor",
        "event_type",
        "entity_type",
        "entity_id",
        "message",
        "metadata",
        "created_at",
    )
    actions = None

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
