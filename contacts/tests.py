from django.contrib import admin
from django.test import TestCase

from contacts.admin import ContactAdmin
from contacts.models import Contact


class ContactAdminTests(TestCase):
    def test_notes_field_follows_tax_category(self):
        form = ContactAdmin(Contact, admin.site).get_form(None)
        fields = list(form.base_fields)

        self.assertEqual(fields[fields.index("tax_category") + 1], "notes")

    def test_contact_list_has_edit_button(self):
        contact = Contact(pk=7, legal_name="Example", rnc_or_id="123")

        button = ContactAdmin(Contact, admin.site).edit_link(contact)

        self.assertIn('href="/admin/contacts/contact/7/change/"', button)
        self.assertIn(">Editar</a>", button)
