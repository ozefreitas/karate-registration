from datetime import date
from io import BytesIO

from django.contrib.auth import get_user_model
from django.test import TestCase
from openpyxl import load_workbook
from rest_framework.test import APIRequestFactory, force_authenticate

from core.models import Category, Event
from draw.models import Bracket, BracketGroup, BracketGroupMember, Match
from draw.views import BracketViewSet
from events.models import Discipline
from registration.models import Person


class ExportBracketDrawTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.admin = user_model.objects.create_user(
            username="draw-export-admin",
            password="test-password",
            role="single_admin",
        )
        self.club = user_model.objects.create_user(
            username="draw-export-club",
            password="test-password",
        )
        event = Event.objects.create(
            name="Draw export test",
            location="Lisbon",
            season="2026/2027",
            event_date=date(2026, 12, 1),
        )
        discipline = Discipline.objects.create(event=event, name="Kumite")
        category = Category.objects.create(
            name="Under 14",
            min_age=12,
            max_age=14,
            min_grad="13",
            max_grad="10",
            gender="Masculino",
        )
        self.bracket = Bracket.objects.create(
            name="Kumite Under 14",
            event=event,
            discipline=discipline,
            category=category,
            draw_type="Liga",
        )
        group = BracketGroup.objects.create(bracket=self.bracket, number=1)
        self.persons = [
            Person.objects.create(
                first_name=f"Athlete{index}",
                last_name="Export",
                graduation="10",
                birth_date=date(2013, 1, index),
                gender="Masculino",
                club=self.club,
            )
            for index in (1, 2)
        ]
        for position, person in enumerate(self.persons, start=1):
            BracketGroupMember.objects.create(
                group=group,
                person=person,
                position=position,
            )
        Match.objects.create(
            bracket=self.bracket,
            group=group,
            contender_1=self.persons[0],
            contender_2=self.persons[1],
            round_number=1,
            match_number=1,
        )
        self.factory = APIRequestFactory()
        self.export_view = BracketViewSet.as_view(
            {"get": "export_bracket_draw"}
        )

    def export(self, query=""):
        request = self.factory.get(
            f"/bracket/{self.bracket.pk}/export_bracket_draw/{query}"
        )
        force_authenticate(request, user=self.admin)
        return self.export_view(request, pk=self.bracket.pk)

    def workbook(self, response):
        return load_workbook(BytesIO(response.content)).active

    def test_listing_export_lists_each_group_member_once(self):
        response = self.export("?download_type=listing")

        self.assertEqual(response.status_code, 200)
        sheet = self.workbook(response)
        self.assertEqual(sheet["A1"].value, "Grupo 1")
        self.assertEqual(
            list(
                sheet.iter_rows(
                    min_row=2,
                    max_row=3,
                    min_col=1,
                    max_col=3,
                    values_only=True,
                )
            ),
            [
                ("Athlete1 Export", self.club.username, None),
                ("Athlete2 Export", self.club.username, None),
            ],
        )

    def test_default_export_keeps_group_matches(self):
        response = self.export()

        self.assertEqual(response.status_code, 200)
        sheet = self.workbook(response)
        self.assertEqual(sheet["A2"].value, "Athlete1 Export")
        self.assertEqual(sheet["A3"].value, "vs")
        self.assertEqual(sheet["A4"].value, "Athlete2 Export")
