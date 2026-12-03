from datetime import date
from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from core.models import Category
from draw.models import Bracket, Match
from draw.views import BracketViewSet
from events.models import Discipline, DisciplineMember, Event
from events.serializers import DisciplinesSerializer
from registration.models import Person


class MergeBracketTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.admin = user_model.objects.create_user(
            username="merge-test-admin",
            password="test-password",
            role="single_admin",
        )
        self.club = user_model.objects.create_user(
            username="merge-test-club",
            password="test-password",
        )
        self.event = Event.objects.create(
            name="Merge test",
            location="Lisbon",
            season="2026/2027",
            event_date=date(2026, 12, 1),
        )
        self.discipline = Discipline.objects.create(
            event=self.event,
            name="Kumite",
        )
        self.source_category = Category.objects.create(
            name="Under 14 light",
            min_age=12,
            max_age=14,
            min_grad="13",
            max_grad="10",
            min_weight=40,
            max_weight=50,
            gender="Masculino",
        )
        self.target_category = Category.objects.create(
            name="Under 14 heavy",
            min_age=12,
            max_age=14,
            min_grad="10",
            max_grad="8",
            min_weight=51,
            max_weight=70,
            gender="Masculino",
        )
        self.discipline.categories.add(
            self.source_category,
            self.target_category,
        )
        self.source_bracket = Bracket.objects.create(
            name="Kumite Under 14 light",
            event=self.event,
            discipline=self.discipline,
            category=self.source_category,
            draw_type="Torneio/Finais",
        )
        self.target_bracket = Bracket.objects.create(
            name="Kumite Under 14 heavy",
            event=self.event,
            discipline=self.discipline,
            category=self.target_category,
            draw_type="Torneio/Finais",
        )
        self.source_match = Match.objects.create(
            bracket=self.source_bracket,
            round_number=0,
            match_number=1,
        )
        self.target_match = Match.objects.create(
            bracket=self.target_bracket,
            round_number=0,
            match_number=1,
        )
        self.persons = [
            Person.objects.create(
                first_name=f"Athlete{index}",
                last_name="Merge",
                graduation="10",
                birth_date=date(2013, 1, index),
                gender="Masculino",
                club=self.club,
            )
            for index in (1, 2)
        ]
        DisciplineMember.objects.create(
            discipline=self.discipline,
            person=self.persons[0],
            category=self.source_category,
        )
        DisciplineMember.objects.create(
            discipline=self.discipline,
            person=self.persons[1],
            category=self.target_category,
        )
        self.factory = APIRequestFactory()
        self.merge_view = BracketViewSet.as_view({"post": "merge_bracket"})

    def merge(self, category_id):
        request = self.factory.post(
            "/brackets/merge_bracket/",
            {
                "name": "Under 14 combined",
                "category_id": category_id,
                "splitClubs": False,
                "splitFavourites": False,
            },
            format="json",
        )
        force_authenticate(request, user=self.admin)
        return self.merge_view(request, pk=self.source_bracket.pk)

    def test_merge_creates_category_draw_and_preserves_existing_brackets(self):
        self.source_bracket.public = True
        self.source_bracket.save(update_fields=["public"])

        response = self.merge(self.target_category.pk)

        self.assertEqual(response.status_code, 200)
        merged_category = Category.objects.get(name="Under 14 combined")
        self.assertEqual(merged_category.min_age, 12)
        self.assertEqual(merged_category.max_age, 14)
        self.assertEqual(merged_category.min_grad, "13")
        self.assertEqual(merged_category.max_grad, "8")
        self.assertEqual(merged_category.min_weight, 40)
        self.assertEqual(merged_category.max_weight, 70)
        archived_registrations = DisciplineMember.objects.filter(
            discipline=self.discipline,
            is_merge_source=True,
        ).order_by("person_id")
        active_registrations = DisciplineMember.objects.filter(
            discipline=self.discipline,
            is_merge_source=False,
        )
        self.assertEqual(
            set(archived_registrations.values_list("category_id", flat=True)),
            {self.source_category.pk, self.target_category.pk},
        )
        self.assertEqual(
            list(active_registrations.values_list("category_id", flat=True)),
            [merged_category.pk, merged_category.pk],
        )
        self.assertEqual(
            set(
                active_registrations.values_list(
                    "merged_from__person_id", flat=True
                )
            ),
            {person.pk for person in self.persons},
        )

        merged_bracket = Bracket.objects.get(
            discipline=self.discipline,
            category=merged_category,
        )
        self.assertEqual(merged_bracket.draw_type, "Torneio/Finais")
        self.assertTrue(merged_bracket.public)
        merged_match = merged_bracket.matches.get(round_number=0, match_number=1)
        self.assertEqual(
            {merged_match.contender_1_id, merged_match.contender_2_id},
            {person.pk for person in self.persons},
        )
        self.assertTrue(
            Bracket.objects.filter(pk=self.source_bracket.pk).exists()
        )
        self.assertTrue(
            Bracket.objects.filter(pk=self.target_bracket.pk).exists()
        )
        self.source_bracket.refresh_from_db()
        self.target_bracket.refresh_from_db()
        self.assertTrue(self.source_bracket.is_merge_archived)
        self.assertTrue(self.target_bracket.is_merge_archived)
        self.assertEqual(self.source_bracket.merged_into, merged_bracket)
        self.assertTrue(
            self.discipline.hidden_categories.filter(
                pk=self.source_category.pk
            ).exists()
        )
        self.assertTrue(Match.objects.filter(pk=self.source_match.pk).exists())
        self.assertTrue(Match.objects.filter(pk=self.target_match.pk).exists())

    def test_merge_generates_a_group_draw_for_a_league_bracket(self):
        self.source_bracket.draw_type = "Liga"
        self.source_bracket.save()
        third_person = Person.objects.create(
            first_name="Athlete3",
            last_name="Merge",
            graduation="10",
            birth_date=date(2013, 1, 3),
            gender="Masculino",
            club=self.club,
        )
        DisciplineMember.objects.create(
            discipline=self.discipline,
            person=third_person,
            category=self.target_category,
        )

        response = self.merge(self.target_category.pk)

        self.assertEqual(response.status_code, 200)
        merged_category = Category.objects.get(name="Under 14 combined")
        merged_bracket = Bracket.objects.get(category=merged_category)
        self.assertEqual(merged_bracket.draw_type, "Liga")
        self.assertEqual(merged_bracket.groups.count(), 1)
        self.assertEqual(merged_bracket.matches.count(), 3)

    def test_clubs_only_see_active_bracket_categories_and_registrations(self):
        response = self.merge(self.target_category.pk)
        self.assertEqual(response.status_code, 200)

        request = SimpleNamespace(
            user=self.club,
            query_params={},
        )
        club_data = DisciplinesSerializer(
            self.discipline,
            context={"request": request},
        ).data
        self.assertEqual(
            [category["id"] for category in club_data["categories"]],
            [Category.objects.get(name="Under 14 combined").pk],
        )
        self.assertEqual(
            len(club_data["individuals"]),
            2,
        )
        self.assertTrue(
            all(
                not registration["is_merge_source"]
                for registration in club_data["individuals"]
            )
        )

        admin_data = DisciplinesSerializer(
            self.discipline,
            context={"request": SimpleNamespace(user=self.admin, query_params={})},
        ).data
        self.assertEqual(len(admin_data["categories"]), 3)
        self.assertEqual(len(admin_data["individuals"]), 4)
        self.assertEqual(
            sum(
                registration["is_merge_source"]
                for registration in admin_data["individuals"]
            ),
            2,
        )

    def test_archived_brackets_are_hidden_from_club_bracket_queries(self):
        response = self.merge(self.target_category.pk)
        self.assertEqual(response.status_code, 200)

        list_view = BracketViewSet.as_view({"get": "list"})
        club_request = self.factory.get(
            "/bracket/",
            {"event": self.event.pk},
        )
        force_authenticate(club_request, user=self.club)
        club_response = list_view(club_request)

        admin_request = self.factory.get(
            "/bracket/",
            {"event": self.event.pk},
        )
        force_authenticate(admin_request, user=self.admin)
        admin_response = list_view(admin_request)

        self.assertEqual(
            [item["id"] for item in club_response.data],
            [Bracket.objects.get(category__name="Under 14 combined").pk],
        )
        self.assertEqual(len(admin_response.data), 3)

    def test_merge_rejects_different_age_ranges_without_changing_registrations(self):
        self.target_category.max_age = 15
        self.target_category.save()

        response = self.merge(self.target_category.pk)

        self.assertEqual(response.status_code, 400)
        self.assertFalse(Category.objects.filter(name="Under 14 combined").exists())
        self.assertEqual(
            DisciplineMember.objects.get(person=self.persons[0]).category,
            self.source_category,
        )
        self.assertEqual(
            DisciplineMember.objects.get(person=self.persons[1]).category,
            self.target_category,
        )
