from django.contrib import admin
from django.test import TestCase

from contacts.admin import ContactAdmin
from contacts.models import Contact


class ContactAdminTests(TestCase):
    def test_notes_field_follows_tax_category(self):
        form = ContactAdmin(Contact, admin.site).get_form(None)
        fields = list(form.base_fields)

        self.assertEqual(fields[fields.index("tax_category") + 1], "notes")
