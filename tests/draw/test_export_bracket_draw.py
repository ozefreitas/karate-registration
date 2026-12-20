from datetime import date
from io import BytesIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from openpyxl import load_workbook
from rest_framework.test import APIRequestFactory, force_authenticate

from core.models import Category, Event
from draw.models import Bracket, BracketGroup, BracketGroupMember, Match
from draw.utils.draw_utils import populate_group_bracket
from draw.views import BracketViewSet
from events.models import Discipline, DisciplineMember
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
        self.persons_view = BracketViewSet.as_view({"get": "persons"})
        self.excluded_persons_view = BracketViewSet.as_view(
            {"get": "excluded_persons"}
        )
        self.regenerate_view = BracketViewSet.as_view(
            {"post": "generate_bracket_draw"}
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

    def test_persons_endpoint_returns_bracket_members_not_category_registrations(
        self,
    ):
        other_category = Category.objects.create(
            name="Other category",
            min_age=12,
            max_age=14,
            min_grad="13",
            max_grad="10",
            gender="Masculino",
        )
        DisciplineMember.objects.create(
            discipline=self.bracket.discipline,
            person=self.persons[0],
            category=other_category,
        )
        unrelated_person = Person.objects.create(
            first_name="Not",
            last_name="Drawn",
            graduation="10",
            birth_date=date(2013, 1, 3),
            gender="Masculino",
            club=self.club,
        )
        DisciplineMember.objects.create(
            discipline=self.bracket.discipline,
            person=unrelated_person,
            category=self.bracket.category,
        )

        request = self.factory.get(f"/bracket/{self.bracket.pk}/persons/")
        force_authenticate(request, user=self.admin)
        response = self.persons_view(request, pk=self.bracket.pk)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            {person["id"] for person in response.data},
            {str(person.pk) for person in self.persons},
        )

    def test_group_member_order_is_randomized_after_club_balancing(self):
        bracket = Bracket.objects.create(
            name="Kumite Under 14 randomized order",
            event=self.bracket.event,
            discipline=self.bracket.discipline,
            category=self.bracket.category,
            draw_type="Liga",
        )
        third_person = Person.objects.create(
            first_name="Athlete3",
            last_name="Export",
            graduation="10",
            birth_date=date(2013, 1, 3),
            gender="Masculino",
            club=self.club,
        )
        registrations = [
            DisciplineMember(person=person)
            for person in [*self.persons, third_person]
        ]

        with patch(
            "draw.utils.draw_utils.distribute_into_groups",
            return_value=[registrations],
        ):
            with patch(
                "draw.utils.draw_utils.random.shuffle",
                side_effect=lambda members: members.reverse(),
            ):
                populate_group_bracket(
                    bracket,
                    registrations,
                    [len(registrations)],
                )

        group = bracket.groups.get(number=1)
        self.assertEqual(
            list(
                group.members.order_by("position").values_list(
                    "person_id", flat=True
                )
            ),
            [third_person.pk, self.persons[1].pk, self.persons[0].pk],
        )

    def test_removed_member_remains_excluded_until_added_again(self):
        third_person = Person.objects.create(
            first_name="Athlete3",
            last_name="Export",
            graduation="10",
            birth_date=date(2013, 1, 3),
            gender="Masculino",
            club=self.club,
        )
        for person in [*self.persons, third_person]:
            DisciplineMember.objects.create(
                discipline=self.bracket.discipline,
                person=person,
                category=self.bracket.category,
            )

        response = self.regenerate(
            self.bracket.pk,
            removed_ids=[str(self.persons[0].pk)],
        )
        self.assertEqual(response.status_code, 200)

        current_bracket = Bracket.objects.get(
            discipline=self.bracket.discipline,
            category=self.bracket.category,
        )
        excluded_response = self.excluded_persons(current_bracket.pk)
        self.assertEqual(excluded_response.status_code, 200)
        self.assertEqual(
            {person["id"] for person in excluded_response.data},
            {str(self.persons[0].pk)},
        )

        response = self.regenerate(current_bracket.pk)
        self.assertEqual(response.status_code, 200)
        current_bracket = Bracket.objects.get(
            discipline=self.bracket.discipline,
            category=self.bracket.category,
        )
        current_member_ids = set(
            BracketGroupMember.objects.filter(
                group__bracket=current_bracket
            ).values_list("person_id", flat=True)
        )
        self.assertNotIn(self.persons[0].pk, current_member_ids)

        response = self.regenerate(
            current_bracket.pk,
            added_ids=[str(self.persons[0].pk)],
        )
        self.assertEqual(response.status_code, 200)
        current_bracket = Bracket.objects.get(
            discipline=self.bracket.discipline,
            category=self.bracket.category,
        )
        current_member_ids = set(
            BracketGroupMember.objects.filter(
                group__bracket=current_bracket
            ).values_list("person_id", flat=True)
        )
        self.assertIn(self.persons[0].pk, current_member_ids)
        self.assertFalse(
            self.excluded_persons(current_bracket.pk).data
        )

    def regenerate(self, bracket_id, *, removed_ids=None, added_ids=None):
        request = self.factory.post(
            f"/bracket/{bracket_id}/generate_bracket_draw/",
            {
                "splitClubs": False,
                "splitFavourites": False,
                "minMembersPerGroup": "1",
                "maxMembersPerGroup": "3",
                "removed_ids": removed_ids or [],
                "added_ids": added_ids or [],
            },
            format="json",
        )
        force_authenticate(request, user=self.admin)
        return self.regenerate_view(request, pk=bracket_id)

    def excluded_persons(self, bracket_id):
        request = self.factory.get(
            f"/bracket/{bracket_id}/excluded-persons/"
        )
        force_authenticate(request, user=self.admin)
        return self.excluded_persons_view(request, pk=bracket_id)
