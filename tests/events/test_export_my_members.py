from datetime import date
from io import BytesIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from openpyxl import load_workbook
from rest_framework import status
from rest_framework.test import APIRequestFactory, force_authenticate

from events.models import Event
from events.views import EventViewSet
from registration.models import Person


class ExportMyMembersTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        parent = user_model.objects.create_user(
            username="export-parent-admin",
            password="test-password",
            role="main_admin",
        )
        self.club = user_model.objects.create_user(
            username="export-child-club",
            password="test-password",
            role="subed_club",
            parent=parent,
        )
        self.other_club = user_model.objects.create_user(
            username="export-other-club",
            password="test-password",
            role="subed_club",
        )
        self.event = Event.objects.create(
            name="Child export test",
            location="Lisbon",
            season="2026/2027",
            event_date=date(2027, 1, 1),
        )
        self.own_member = self.create_member(self.club, "Own")
        self.other_member = self.create_member(self.other_club, "Other")
        self.event.individuals.add(self.own_member, self.other_member)
        self.factory = APIRequestFactory()
        self.export_view = EventViewSet.as_view(
            {"get": "export_my_members_excel"}
        )

    def create_member(self, club, first_name):
        return Person.objects.create(
            first_name=first_name,
            last_name="Export",
            graduation="10",
            birth_date=date(2010, 1, 1),
            gender="Masculino",
            club=club,
        )

    def export(self, user):
        request = self.factory.get(
            f"/events/{self.event.pk}/export_my_members_excel/"
        )
        force_authenticate(request, user=user)
        with patch(
            "events.views.config",
            side_effect=lambda key: {
                "AGE_CALC_REF": "true",
                "MAIN_ADMIN": "Admin",
            }[key],
        ):
            return self.export_view(request, pk=self.event.pk)

    def test_subed_club_export_contains_only_its_members(self):
        response = self.export(self.club)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        workbook = load_workbook(BytesIO(response.content))
        members_sheet = workbook["Members"]
        exported_names = [
            members_sheet.cell(row=row, column=2).value
            for row in range(2, members_sheet.max_row + 1)
        ]

        self.assertEqual(exported_names, ["Own Export"])
        all_members_sheet = workbook["All Members"]
        self.assertEqual(all_members_sheet["A2"].value, self.club.username)
        self.assertEqual(all_members_sheet["B2"].value, "Own Export")
        self.assertIsNone(all_members_sheet["A3"].value)

    def test_non_subed_club_cannot_use_child_export(self):
        free_club = get_user_model().objects.create_user(
            username="export-free-club",
            password="test-password",
            role="free_club",
        )

        response = self.export(free_club)

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
