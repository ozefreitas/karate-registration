from django.conf import settings
from django_filters.rest_framework import DjangoFilterBackend
from django.utils import timezone
from django.http import HttpResponse
from django.db.models import Q, Prefetch, Max, Count
from decouple import config
import statistics
from datetime import timedelta, datetime, date
import openpyxl
import math

from .filters import DisciplinesFilters, EventsFilters
from clubs.models import ClubRatingAudit
from .models import Event, Discipline, Announcement, DisciplineMember, DisciplineTeam, EventDorsal
from registration.models import Person, Team
from core.permissions import IsAuthenticatedOrReadOnly, EventIndividualsPermission, EventPermission, IsAdminRoleorHigherForGET, IsAdminRoleorHigher, IsSubedClubAccount
from core.models import Category, Notification
from core.serializers.categories import CategoryStatsSerializer
from events import serializers
from registration.serializers import serializers as registrationSerializers
from clubs.serializers import RatingSerializer, CheckEventRateSerializer
from core.utils.utils import apply_search, calc_age
from registration.utils.utils import get_comp_age, athlete_age
from core.views import MultipleSerializersMixIn
from draw.models import Match, Bracket
from draw.utils import draw_utils as DrawUtils

from rest_framework import viewsets, filters, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.generics import ListAPIView
from rest_framework.response import Response
from rest_framework.decorators import action

from drf_spectacular.utils import extend_schema, OpenApiParameter
from drf_spectacular.types import OpenApiTypes

# Create your views here.

class EventViewSet(MultipleSerializersMixIn, viewsets.ModelViewSet):
    queryset=Event.objects.all()
    serializer_class=serializers.EventsSerializer
    permission_classes = [EventPermission]
    filter_backends = [DjangoFilterBackend, filters.OrderingFilter]
    ordering_fields = ["name", "event_date", "start_registration"]
    filterset_class = EventsFilters

    serializer_classes = {
        "list": serializers.CompactEventsSerializer,
        "create": serializers.CreateEventSerializer,
        "update": serializers.UpdateEventSerializer
    }

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="q",
                type=OpenApiTypes.STR,
                location=OpenApiParameter.QUERY,
                required=False,
                description="Full-text search across name fields",
            )
        ]
    )
    def list(self, request, *args, **kwargs):
        return super().list(request, *args, **kwargs)

    def get_queryset(self):
        qs = super().get_queryset()
        user = self.request.user
        role = getattr(user, "role", None)
        now = timezone.now()

        if role in ['main_admin', 'single_admin', 'superuser']:
            qs = qs.filter(
                Q(created_by__isnull=True) | Q(created_by__role__in=['main_admin', 'single_admin', 'superuser'])
            ).order_by("event_date")

        if role == 'subed_club':
            qs = qs.filter(
                Q(created_by__isnull=True) | Q(created_by=user) | Q(created_by__role__in=['main_admin', 'single_admin', 'superuser'])
            ).order_by("event_date")

        if role == 'free_club':
            future_7 = now + timedelta(days=7)
            qs = qs.filter(
                Q(start_registration__isnull=False, start_registration__lte=now, event_date__gte=now, created_by__isnull=True)
                |
                Q(start_registration__isnull=True, event_date__gte=now, event_date__lte=future_7, created_by__isnull=True)
            ).order_by("event_date")

        if role == "technician":
            qs = qs.filter(Q(created_by__isnull=True) | Q(created_by__role__in=['main_admin']), event_date=now).order_by("event_date")

        # Everyone else sees only admin-created events
        qs = qs.filter(Q(created_by__isnull=True) | Q(created_by__role__in=['main_admin'])).order_by("event_date")

        query = self.request.query_params.get("q", "").strip()
        if query:
            qs = apply_search(qs, query)
    
        return qs

    def perform_create(self, serializer):
        user = self.request.user
        serializer.save(created_by=user)

    @action(detail=False, methods=["get"], url_path="next_event")
    def next_event(self, request):
        now = timezone.localtime()
        next_event = (
            self.get_queryset()
            .filter(event_date__gte=now)
            .order_by("event_date")
            .first()
        )

        if not next_event:
            return Response(None)
        serializer = serializers.CompactEventsSerializer(
            next_event, context={"request": request}
        )
        return Response(serializer.data)
    
    @action(detail=False, methods=["get"], url_path="last_event")
    def last_event(self, request):
        now = timezone.now()
        last_event = self.get_queryset().filter(event_date__gte=now).order_by('event_date').last()
        if last_event is None:
            return Response([])
        serializer = serializers.CompactEventsSerializer(last_event, context={'request': request})
        return Response(serializer.data)
    
    @action(detail=True, 
            methods=["post"], 
            url_path="add_member", 
            serializer_class=serializers.AddMemberSerializer, 
            permission_classes=[EventIndividualsPermission])
    def add_member(self, request, pk=None):
        event = self.get_object()
        serializer = serializers.AddMemberSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        member_id = serializer.validated_data["member_id"]

        try:
            member = Person.objects.get(id=member_id)

            if event.has_registrations and datetime.date.today() > event.retifications_deadline:
                return Response({"error": "As inscrições para este Evento estão fechadas!"}, status=status.HTTP_403_FORBIDDEN)
        
            event.individuals.add(member)

            return Response({"message": "Atleta(s) adicionado(a)(s) a este evento!"}, status=status.HTTP_200_OK)
        except Person.DoesNotExist:
            return Response({"error": "Ocorreu um erro ao adicionar este(s) Atleta(s)!"}, status=status.HTTP_404_NOT_FOUND)

    @action(detail=True, 
            methods=["post"], 
            url_path="delete_member", 
            serializer_class=serializers.DeleteMemberSerializer, 
            permission_classes=[EventIndividualsPermission])
    def delete_member(self, request, pk=None):
        event = self.get_object()
        serializer = serializers.DeleteMemberSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        member_id = serializer.validated_data["member_id"]

        try:
            member = Person.objects.get(id=member_id)
            event.individuals.remove(member)

            return Response({"message": "Atleta(s) removido(a)(s) deste evento!"}, status=status.HTTP_200_OK)
        except Person.DoesNotExist:
            return Response({"error": "Ocorreu um erro ao remover este(s) Atleta(s)!"}, status=status.HTTP_404_NOT_FOUND)


    @extend_schema(responses=CheckEventRateSerializer)
    @action(detail=True, methods=["get"], url_path="check_event_rate", permission_classes=[IsAuthenticated])
    def check_event_rate(self, request, pk=None):
        event = self.get_object()
        now = timezone.now().date()
        if now < event.event_date:
            return Response({
                "status": "error",
                "code": "event_not_ended",
                "message": "Este Evento ainda não foi realizado."
            }, status=status.HTTP_200_OK)
        if ClubRatingAudit.objects.filter(club=request.user, event=event).exists():
            return Response({
                "status": "warning",
                "code": "already_rated",
                "message": "Já fez a sua avaliação deste evento."
            }, status=status.HTTP_200_OK)

        return Response({
            "status": "success",
            "code": "can_rate",
            "message": "Pode fazer a sua avaliação deste evento."
        }, status=status.HTTP_200_OK)
    

    @extend_schema(responses=CheckEventRateSerializer)
    @action(detail=True, methods=["post"], url_path="rate_event", serializer_class=RatingSerializer)
    def rate_event(self, request, pk=None):
        event = self.get_object()
        serializer = RatingSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        rating = serializer.validated_data["rating_signal"]
        try:
            event_ratings = ClubRatingAudit.objects.filter(event=event)
            if event_ratings.exists():
                ratings = [event.rating for event in event_ratings]
                ratings = ratings.append(rating)
            else:
                ratings = [rating]
            mean_rating = statistics.mean(ratings)
            event.rating = mean_rating
            event.save()
            ClubRatingAudit.objects.create(club=request.user, event=event, rating=rating)
            return Response({"message": "Obrigado pela sua opinião!"}, status=status.HTTP_200_OK)
        except Exception as e:
            return Response({"error": "Ocorreu um erro ao avaliar este Evento!", "message": e}, status=status.HTTP_400_BAD_REQUEST)
    

    # @extend_schema(
    #     responses={
    #         200: OpenApiResponse(
    #             response=OpenApiTypes.BINARY,
    #             description="Excel file with event members",
    #         )
    #     }
    # )
    @action(detail=True, methods=["get"], url_path="export_members_excel", permission_classes=[IsAdminRoleorHigherForGET])
    def export_members_excel(self, request, pk=None, club=None):
        event = self.get_object()
        season = event.season.split("/")[0]
        disciplines = event.disciplines.all()
        age_method = config('AGE_CALC_REF')

        # Preload all dorsals for this event
        event_dorsals = EventDorsal.objects.filter(event=event)
        if club is not None:
            event_dorsals = event_dorsals.filter(person__club=club)
        dorsals = {ed.person_id: ed.dorsal for ed in event_dorsals}

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Members"

        headers = ["Dojo", "Nome", "Idade", f"Nº {config('MAIN_ADMIN')}", "Género"]

        if list(disciplines) != []:
            headers.append("Modalidade")

        if event.has_categories:
            headers.append("Escalão")

        if event.encounter_type == "comp" and club is not None:
            headers.append("Dorsal")

        ws.append(headers)

        # collect every unique person (individual or team athlete) for the "All Members" sheet
        all_persons_set = {}

        if list(disciplines) == []:
            event_members = event.individuals.select_related("club")
            if club is not None:
                event_members = event_members.filter(club=club)
            for member in event_members.all():
                event_age = get_comp_age(member.birth_date) if age_method == "true" else calc_age(age_method, member.birth_date, season)
                row = [
                    getattr(member.club, "username", ""),
                    getattr(member, "first_name", "") + " " + getattr(member, "last_name", ""),
                    event_age,
                    getattr(member, "id_number", ""),
                    getattr(member, "gender", ""),
                ]
                if event.encounter_type == "comp":
                    dorsal = dorsals.get(member.id)
                    row.append(str(dorsal).zfill(3) if dorsal else "")
                ws.append(row)
                all_persons_set[member.id] = member

        else:
            all_members = []

            for discipline in disciplines:
                members_qs = DisciplineMember.objects.filter(
                    discipline=discipline,
                    is_merge_source=False,
                ).select_related("person", "person__club", "category")
                if club is not None:
                    members_qs = members_qs.filter(person__club=club)

                for dm in members_qs:
                    member = dm.person
                    event_age = get_comp_age(member.birth_date) if age_method == "true" else calc_age(age_method, member.birth_date, season)
                    all_persons_set[member.id] = member

                    if not event.has_categories:
                        row = [
                            getattr(member.club, "username", ""),
                            getattr(member, "first_name", "") + " " + getattr(member, "last_name", ""),
                            event_age,
                            getattr(member, "id_number", ""),
                            getattr(member, "gender", ""),
                            discipline.name,
                        ]
                        if event.encounter_type == "comp":
                            dorsal = dorsals.get(member.id)
                            row.append(str(dorsal).zfill(3) if dorsal else "")
                        ws.append(row)
                    else:
                        all_members.append((discipline, member, event_age, dm.category))

                # also sweep team athletes so they end up in the "All Members" sheet
                teams = discipline.teams.select_related("club")
                if club is not None:
                    teams = teams.filter(club=club)
                for team in teams.all():
                    for athlete in (
                        team.athlete1,
                        team.athlete2,
                        team.athlete3,
                        team.athlete4,
                        team.athlete5,
                    ):
                        if athlete is not None:
                            all_persons_set[athlete.id] = athlete

            all_members_sorted = sorted(
                all_members,
                key=lambda x: (
                    getattr(x[1].club, "username", "").lower(),
                    getattr(x[1], "first_name", "").lower(),
                ),
            )

            for discipline, member, event_age, category in all_members_sorted:
                dorsal = dorsals.get(member.id)
                category_str = getattr(category, "name", "") or ""
                if getattr(category, "min_weight", None) is not None:
                    category_str += " + " + str(getattr(category, "min_weight"))
                elif getattr(category, "max_weight", None) is not None:
                    category_str += " - " + str(getattr(category, "max_weight"))
                ws.append([
                    getattr(member.club, "username", ""),
                    getattr(member, "first_name", "") + " " + getattr(member, "last_name", ""),
                    event_age,
                    getattr(member, "id_number", ""),
                    getattr(member, "gender", ""),
                    discipline.name,
                    category_str,
                    str(dorsal).zfill(3) if dorsal else "",
                ])

            # --- Teams sheet ---
            ws_teams = wb.create_sheet(title="Teams")
            team_headers = [
                "Equipa",
                "Dojo",
                "Modalidade",
                "Escalão",
                "Género",
                "Atleta 1",
                "Atleta 2", 
                "Atleta 3",
                "Dorsal 1",
                "Dorsal 2", 
                "Dorsal 3",
                "Suplente",
                "Dorsal Suplente"
            ]
            ws_teams.append(team_headers)

            def get_person_info(person):
                if not person:
                    return "", ""
                full_name = f"{person.first_name} {person.last_name}"
                dorsal = dorsals.get(person.id)
                return full_name, str(dorsal).zfill(3) if dorsal else ""

            for discipline in disciplines:
                teams = discipline.teams.select_related("club")
                if club is not None:
                    teams = teams.filter(club=club)
                for team in teams.all():
                    p1_name, p1_dorsal = get_person_info(team.athlete1)
                    p2_name, p2_dorsal = get_person_info(team.athlete2)
                    p3_name, p3_dorsal = get_person_info(team.athlete3)
                    p4_name, p4_dorsal = get_person_info(team.athlete4)

                    team_club = next(
                        (
                            getattr(p.club, "username", "")
                            for p in [team.athlete1, team.athlete2, team.athlete3, team.athlete4]
                            if p and p.club
                        ),
                        "",
                    )

                    team_category = getattr(team, "category", "")

                    ws_teams.append([
                        getattr(team, "name", ""),
                        team_club,
                        discipline.name,
                        getattr(team_category, "name", ""),
                        getattr(team, "gender", ""),
                        p1_name,
                        p2_name, 
                        p3_name, 
                        p1_dorsal, 
                        p2_dorsal, 
                        p3_dorsal,
                        p4_name,
                        p4_dorsal,
                    ])

        # all Members sheet (club, name, id_number, dorsal - individuals + team athletes
        ws_all = wb.create_sheet(title="All Members")
        ws_all.append(["Dojo", "Nome", f"Nº {config('MAIN_ADMIN')}", "Dorsal"])

        all_persons_sorted = sorted(
            all_persons_set.values(),
            key=lambda p: (
                getattr(p.club, "username", "").lower() if getattr(p, "club", None) else "",
                getattr(p, "first_name", "").lower(),
                getattr(p, "last_name", "").lower(),
            ),
        )

        for person in all_persons_sorted:
            dorsal = dorsals.get(person.id)
            ws_all.append([
                getattr(person.club, "username", ""),
                getattr(person, "first_name", "") + " " + getattr(person, "last_name", ""),
                getattr(person, "id_number", ""),
                str(dorsal).zfill(3) if dorsal else "",
            ])

        # save after all sheets are fully built
        response = HttpResponse(
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        response["Content-Disposition"] = f'attachment; filename="event_{event.id}_members.xlsx"'
        wb.save(response)

        return response

    @action(
        detail=True,
        methods=["get"],
        url_path="export_my_members_excel",
        permission_classes=[IsSubedClubAccount, EventPermission],
    )
    def export_my_members_excel(self, request, pk=None):
        return self.export_members_excel(request, pk, club=request.user)

    @extend_schema(
        summary="Category registration statistics for an event",
        description="Returns the number of registered members per category (and discipline) for the given event. Categories with no registrations are omitted.",
        responses=CategoryStatsSerializer(many=True),
    )
    @action(detail=True, methods=["get"], url_path="category_stats", permission_classes=[IsAdminRoleorHigherForGET])
    def category_stats(self, request, pk=None):
        event = self.get_object()

        stats = (
            DisciplineMember.objects
            .filter(
                discipline__event=event,
                category__isnull=False,
                is_merge_source=False,
            )
            .values(
                "discipline__id",
                "discipline__name",
                "category__id",
                "category__name",
                "category__min_weight",
                "category__max_weight",
                "category__gender"
            )
            .annotate(member_count=Count("id"))
            .order_by("discipline__name", "category__name")
        )

        team_stats = (
            DisciplineTeam.objects
            .filter(discipline__event=event, team__category__isnull=False)
            .values(
                "discipline__id",
                "discipline__name",
                "team__category__id",
                "team__category__name",
                "team__category__min_weight",
                "team__category__max_weight",
                "team__category__gender"
            )
            .annotate(team_count=Count("id"))
            .order_by("discipline__name", "team__category__name")
        )

        data = []
        for row in stats:
            category_str = row["category__name"] + " " + row["category__gender"]
            if row["category__min_weight"] is not None:
                category_str += " +" + str(row["category__min_weight"]) + "kg"
            elif row["category__max_weight"] is not None:
                category_str += " -" + str(row["category__max_weight"]) + "kg"

            data.append(
                {
                    "is_team": False,
                    "discipline_id": row["discipline__id"],
                    "discipline_name": row["discipline__name"],
                    "category_id": row["category__id"],
                    "category_name": category_str,
                    "count": row["member_count"],
                }
            )
        
        for row in team_stats:
            category_str = row["team__category__name"] + " " + row["team__category__gender"]
            if row["team__category__min_weight"] is not None:
                category_str += " +" + str(row["team__category__min_weight"]) + "kg"
            elif row["team__category__max_weight"] is not None:
                category_str += " -" + str(row["team__category__max_weight"]) + "kg"

            data.append(
                {
                    "is_team": True,
                    "discipline_id": row["discipline__id"],
                    "discipline_name": row["discipline__name"],
                    "category_id": row["team__category__id"],
                    "category_name": category_str,
                    "count": row["team_count"],
                }
            )

        return Response(data)

    @extend_schema(
        request=serializers.GenerateDrawRequestSerializer,
        responses=serializers.GenerateDrawResponseSerializer,
    )
    @action(
        detail=True,
        methods=["post"],
        url_path="generate_draw",
        permission_classes=[IsAdminRoleorHigher]
    )
    def generate_draw(self, request, pk=None):
        event = self.get_object()
        if event.encounter_type != "comp" or not event.has_registrations:
            return Response(
                    {"message": f"Este Evento não se qualifica para a criação de um Sorteio ({event.encounter_type})."},
                    status=status.HTTP_400_BAD_REQUEST
                 )

        serializer = serializers.GenerateDrawRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        # remove previous dorsals for event
        to_deletion = EventDorsal.objects.filter(event=event)
        for to_delete in to_deletion:
            to_delete.delete()

        # collect all unique persons across all disciplines first
        all_persons = set()
        for discipline in event.disciplines.all():
            for category in discipline.categories.all():
                # individual registrations
                registrations = DisciplineMember.objects.filter(
                    category=category,
                    discipline=discipline,
                    is_merge_source=False,
                )
                for reg in registrations:
                    all_persons.add(reg.person)

                # team registrations - pull every athlete slot from each team
                team_regs = DisciplineTeam.objects.filter(
                    discipline=discipline,
                    team__category=category
                ).select_related("team")
                for team_reg in team_regs:
                    team = team_reg.team
                    for athlete in (
                        team.athlete1,
                        team.athlete2,
                        team.athlete3,
                        team.athlete4,
                        team.athlete5,
                    ):
                        if athlete is not None:
                            all_persons.add(athlete)

        # assign dorsals to persons that don't have one yet for this event
        next_dorsal = (EventDorsal.objects.filter(event=event)
                    .aggregate(Max("dorsal"))["dorsal__max"] or 0) + 1

        # sort by club name, and name of the person
        all_persons = sorted(
            all_persons,
            key=lambda p: (p.club.username if p.club else "", p.first_name, p.last_name)
        )
        for person in all_persons:
            EventDorsal.objects.get_or_create(
                event=event,
                person=person,
                defaults={"dorsal": next_dorsal}
            )
            next_dorsal += 1

        # remove previous brackets for event
        to_deletion = Bracket.objects.filter(event=event)
        for to_delete in to_deletion:
            to_delete.delete()

        formats = serializer.validated_data["disciplines"]

        for discipline_format in formats:

            if discipline_format["format"] == "torneio":
                DrawUtils.generate_torneio_draw(event, discipline_format)
            
            elif discipline_format["format"] == "grupos":
                DrawUtils.generate_group_draw(event, discipline_format)

            elif discipline_format["format"] == "misto":
                DrawUtils.generate_torneio_draw(event, discipline_format, True)

        # remove previous notification for available draw for this event
        previous_notifications = Notification.objects.filter(type__in=["draw_available", "draw_patched"], target_event=event)
        for previous_notification in previous_notifications:
            previous_notification.delete()

        if serializer.validated_data["notificate"]:
            children_acounts = request.user.children.exclude(role="technician")
        
            for children in children_acounts:
                Notification.objects.create(
                                    notification=f'O sorteio para o Evento {event.name} foi criado e pode agora ser consultado.',
                                    type="draw_available",
                                    target_event=event,
                                    club_user=children,
                                    can_remove=True
                                )

        return Response(
                    {"message": "Sorteio gerado com sucesso."},
                    status=status.HTTP_200_OK
                )
    

    @action(
        detail=True,
        methods=["post"],
        url_path="generate_draw_pdf",
        permission_classes=[IsAdminRoleorHigher]
    )
    def generate_draw_pdf(self, request, pk=None):
        event = self.get_object()
        disciplines = event.disciplines.all()
        age_method = config('AGE_CALC_REF')

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Members"
        
        response = HttpResponse(
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        response["Content-Disposition"] = (
            f'attachment; filename="event_{event.id}_members.xlsx"'
        )
        wb.save(response)
        return response
    

    @extend_schema(
        responses=serializers.GenerateDrawResponseSerializer,
    )
    @action(
        detail=True, 
        methods=["delete"], 
        url_path="delete_draw", 
        permission_classes=[IsAdminRoleorHigher]
        )
    def delete_draw(self, request, pk=None):
        event = self.get_object()

        brackets = event.brackets.all()

        if len(brackets) == 0:
            return Response({"message": "Sorteio não encontrado."}, status=status.HTTP_404_NOT_FOUND)

        for bracket in brackets:
            bracket.delete()
        
        children_acounts = request.user.children.exclude(role="technician")

        # remove previous notification for available draw for this event
        previous_notifications = Notification.objects.filter(type="draw_available", target_event=event)
        for previous_notification in previous_notifications:
            previous_notification.delete()

        for children in children_acounts:
            Notification.objects.create(
                                        notification=f'O sorteio para o Evento {event.name} foi eliminado.',
                                        target_event=event,
                                        type="draw_patched",
                                        can_remove=True,
                                        club_user=children
                                    )

        return Response(
                {"message": "Sorteio eliminado."},
                status=status.HTTP_200_OK
            )

    @extend_schema(responses={200: serializers.EventRegistrationCountSerializer(many=True)})
    @action(detail=False, methods=["get"], url_path="registration-counts")
    def registration_counts(self, request):
        queryset = Event.objects.prefetch_related(
            "individuals",
            Prefetch("disciplines", queryset=Discipline.objects.filter(is_coach=False, event__created_by=request.user).prefetch_related("individuals"))
        )
        serializer = serializers.EventRegistrationCountSerializer(queryset, many=True)
        return Response(serializer.data)


class DisciplineViewSet(MultipleSerializersMixIn, viewsets.ModelViewSet):
    queryset=Discipline.objects.all().order_by("name")
    serializer_class=serializers.DisciplinesSerializer
    permission_classes = [IsAuthenticatedOrReadOnly]
    filter_backends = [DjangoFilterBackend]
    filterset_class = DisciplinesFilters

    serializer_classes = {
        "create": serializers.CreateDisciplineSerializer,
        "update": serializers.UpdateDisciplineSerializer
    }

    # def get_serializer_context(self):
    #     # extend context with request (already included by default in DRF)
    #     context = super().get_serializer_context()
    #     return context

    @action(
            detail=True, 
            methods=["post"], 
            url_path="add_member", 
            serializer_class=serializers.AddDisciplineMemberSerializer, 
            permission_classes=[IsAuthenticated]
            )
    def add_member(self, request, pk=None):
        age_method = config('AGE_CALC_REF')
        discipline = self.get_object()
        serializer = serializers.AddDisciplineMemberSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        member_id = serializer.validated_data["member_id"]
        # will be used to check the season events is taking place in
        event_id = serializer.validated_data["event_id"]
        chosen_category = serializer.validated_data.pop("chosen_category", None)

        try:
            member = Person.objects.get(id=member_id)
        except Person.DoesNotExist:
            return Response({"error": "Um erro ocurreu ao adicionar este(s) Membro(s)"}, status=status.HTTP_404_NOT_FOUND)
    
        try:
            event = Event.objects.get(id=event_id)

            if not event.has_registrations:
                return Response({"error": "Este Evento não aceita inscrições de Membros!"}, status=status.HTTP_403_FORBIDDEN)
            
        except Event.DoesNotExist:
            return Response({"error": "Um erro ocurreu ao adicionar este(s) Membro(s)"}, status=status.HTTP_404_NOT_FOUND)

        if event.has_registrations and date.today() > event.retifications_deadline:
            return Response({"error": "As inscrições para este Evento estão fechadas!"}, status=status.HTTP_403_FORBIDDEN)
        
        season = event.season.split("/")[0]
        event_age = get_comp_age(member.birth_date) if age_method == "true" else calc_age(age_method, member.birth_date, season)

        if not event.has_categories:
            discipline.add_member(member, None)
            return Response({"message": "Membro(s) adicionado(s) a esta Modalidade"}, status=status.HTTP_200_OK)

        # if targeted discipline has no categories, it is assumed that anyone can be registered
        if discipline.categories.count() == 0:
            # TODO: quick fix for coaches only allow more than 1º Dan
            if float(member.graduation) > 6:
                return Response({"error": "Treinadores têm de ter graduação superior a 1º Dan!"}, status=status.HTTP_400_BAD_REQUEST)
            else:
                discipline.add_member(member, None)
                return Response({"message": "Treinador(es) adicionado(s) a este Evento."}, status=status.HTTP_200_OK)
        
        available_categories = discipline.categories.exclude(
            pk__in=discipline.hidden_categories.values("pk")
        )
        if chosen_category is not None and chosen_category != "":
            categories = available_categories.filter(id=chosen_category)
        else:
            categories = available_categories.filter(
                gender=member.gender,
                min_age__lte=event_age,
                max_age__gte=event_age,
            )

        if list(categories) == []:
            return Response({"error": "Não existem Escalões que satisfaçam este(s) Membro(s)."}, status=status.HTTP_400_BAD_REQUEST)

        if len(list(categories)) > 1:
            # Try to narrow down by weight before asking the user to pick
            if len(list(categories)) == 2 and member.weight is not None:
                weight_filtered = categories.filter(
                    Q(min_weight__lt=member.weight) | Q(min_weight__isnull=True),
                    Q(max_weight__gte=member.weight) | Q(max_weight__isnull=True),
                )
                if weight_filtered.count() == 1:
                    categories = weight_filtered
                elif weight_filtered.count() == 0:
                    return Response({"error": "Não existem Escalões que satisfaçam o peso deste Membro."}, status=status.HTTP_400_BAD_REQUEST)
                else:
                    # Still ambiguous even after weight filter — ask user
                    return Response({
                        "status": "info",
                        "message": "Existe mais que um Escalão possível para inscrever esta Membro. Selecione apenas um.",
                        "category_ids": weight_filtered.values_list("id", flat=True)
                    }, status=status.HTTP_200_OK)
            else:
                # No weight to filter on — ask user to pick
                return Response({
                    "status": "info",
                    "message": "Existe mais que um Escalão possível para inscrever esta Membro. Selecione apenas um.",
                    "category_ids": categories.values_list("id", flat=True)
                }, status=status.HTTP_200_OK)

        base_category = categories.get()

        min_grad = float(base_category.min_grad) if base_category.min_grad is not None and base_category.min_grad != "" else None
        max_grad = float(base_category.max_grad) if base_category.max_grad is not None and base_category.max_grad != "" else None
        grad = float(member.graduation) if member.graduation is not None and member.graduation != "" else None

        # Graduations
        if min_grad is None and max_grad is None:
            pass
        if min_grad is not None and max_grad is not None:
            if min_grad > grad > max_grad:
                pass
            else:
                return Response({"error": "Graduação não está dentro dos limites estipulados para o Escalão."}, status=status.HTTP_400_BAD_REQUEST)
        if max_grad is not None:
            if grad < max_grad:
                return Response({"error": "Graduação máxima para este Escalão não respeitada."}, status=status.HTTP_400_BAD_REQUEST)
        if min_grad is not None:
            if grad > min_grad:
                return Response({"error": "Graduação mínima para este Escalão não respeitada."}, status=status.HTTP_400_BAD_REQUEST)
            
        # Weights
        if base_category.min_weight is None and base_category.max_weight is None:
            discipline.add_member(member, base_category)
        else:
            if member.weight is None:
                return Response({
                    "status": "info",
                    "message": "O escalão disponível para este Atleta pede que adicione um peso."
                }, status=status.HTTP_200_OK)

            min_w = base_category.min_weight
            max_w = base_category.max_weight

            if min_w is not None and max_w is not None:
                if min_w <= member.weight <= max_w:
                    discipline.add_member(member, base_category)
                else:
                    return Response({"error": "Peso não está dentro dos limites estipulados para o Escalão."}, status=status.HTTP_400_BAD_REQUEST)
            elif max_w is not None:  # only upper bound (e.g. max 75kg)
                if member.weight <= max_w:
                    discipline.add_member(member, base_category)
                else:
                    return Response({"error": "Peso acima do máximo para este Escalão."}, status=status.HTTP_400_BAD_REQUEST)
            elif min_w is not None:  # only lower bound (e.g. min 75kg)
                if member.weight >= min_w:
                    discipline.add_member(member, base_category)
                else:
                    return Response({"error": "Peso abaixo do mínimo para este Escalão."}, status=status.HTTP_400_BAD_REQUEST)

        return Response({"message": "Membro adicionado a esta(s) Modalidade(s)."}, status=status.HTTP_200_OK)
    

    @action(
            detail=True, 
            methods=["post"], 
            url_path="delete_member", 
            serializer_class=serializers.DeleteMemberSerializer
            )
    def delete_member(self, request, pk=None):
        discipline = self.get_object()
        serializer = serializers.DeleteMemberSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        member_id = serializer.validated_data["member_id"]

        try:
            member = Person.objects.get(id=member_id)
            DisciplineMember.objects.filter(
                discipline=discipline,
                person=member,
                is_merge_source=False,
            ).delete()

            if discipline.is_coach:
                return Response({"message": "Treinador removido."}, status=status.HTTP_200_OK)
            else:
                return Response({"message": f"Atleta removido de {discipline.name}."}, status=status.HTTP_200_OK)
        except Person.DoesNotExist:
            return Response({"error": "Ocorreu um erro ao remover este Atleta."}, status=status.HTTP_404_NOT_FOUND)
    

    @action(detail=True, methods=['delete'], url_path="delete_all_individuals")
    def delete_all_individuals(self, request, pk=None):
        try:
            discipline = self.get_object()
        except Discipline.DoesNotExist:
            return Response(
                    {"error": "Ocorreu um erro a remover estes Atletas. Tente mais tarde ou contacte o administrador."},
                    status=status.HTTP_200_OK
                )
        try:
            individuals_count = DisciplineMember.objects.filter(
                discipline=discipline,
                person__club=request.user,
                is_merge_source=False,
            ).count()
            DisciplineMember.objects.filter(
                discipline=discipline,
                person__club=request.user,
                is_merge_source=False,
            ).delete()
        except DisciplineMember.DoesNotExist:
            return Response({"error": "Ocorreu um erro ao remover todos os Atletas desta Modalidade."}, status=status.HTTP_404_NOT_FOUND)
        
        if individuals_count <= 1:
            message = f'Atleta removido de {discipline.name}.' if not discipline.is_coach else 'Treinador removido.'
            return Response(
                {"message": message},
                status=status.HTTP_200_OK
            )
        else:
            message = f"Removidos {individuals_count} Atletas de {discipline.name}." if not discipline.is_coach else f'Removidos {individuals_count} Treinadores.'
            return Response(
                {"message": message},
                status=status.HTTP_200_OK
            )
    

    @action(detail=True, methods=["post"], url_path="add_bulk_members", serializer_class=serializers.AddDisciplineBulkMembersSerializer, permission_classes=[IsAuthenticated])
    def add_members(self, request, pk=None):
        age_method = config('AGE_CALC_REF')
        discipline = self.get_object()
        serializer = serializers.AddDisciplineMembersSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        member_ids = serializer.validated_data["member_ids"]
        event_id = serializer.validated_data["event_id"]

        # --- Validate event once ---
        try:
            event = Event.objects.get(id=event_id)
        except Event.DoesNotExist:
            return Response({"error": "Um erro ocurreu ao adicionar este(s) Membro(s)"}, status=status.HTTP_404_NOT_FOUND)

        if not event.has_registrations:
            return Response({"error": "Este Evento não aceita inscrições de Membros!"}, status=status.HTTP_403_FORBIDDEN)

        if date.today() > event.retifications_deadline:
            return Response({"error": "As inscrições para este Evento estão fechadas!"}, status=status.HTTP_403_FORBIDDEN)

        season = event.season.split("/")[0]

        # --- Fetch all members in one query ---
        members = Person.objects.filter(id__in=member_ids)
        if members.count() != len(member_ids):
            return Response({"error": "Um ou mais membros não foram encontrados."}, status=status.HTTP_404_NOT_FOUND)

        # --- Per-member logic ---
        errors = []
        added = []

        for member in members:
            event_age = get_comp_age(member.birth_date) if age_method == "true" else calc_age(age_method, member.birth_date, season)

            if not event.has_categories:
                discipline.add_member(member, None)
                added.append(member.id)
                continue

            if discipline.categories.count() == 0:
                if float(member.graduation) > 6:
                    errors.append({"member_id": member.id, "error": "Treinadores têm de ter graduação superior a 1º Dan!"})
                else:
                    discipline.add_member(member, None)
                    added.append(member.id)
                continue

            # ... rest of your per-member category logic

        if errors:
            return Response({
                "status": "info",
                "message": "Alguns membros não foram adicionados.",
                "added": added,
                "errors": errors,
            }, status=status.HTTP_207_MULTI_STATUS)

        return Response({"message": "Membro(s) adicionado(s) a esta Modalidade"}, status=status.HTTP_200_OK)

    
    @action(detail=True, methods=["post"], url_path="add_team", serializer_class=registrationSerializers.CreateTeamSerializer)
    def add_team(self, request, pk=None):
        serializer = registrationSerializers.CreateTeamSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        chosen_category = serializer.validated_data.pop("chosen_category", None)

        last_team = Team.objects.filter(club=self.request.user).order_by("team_number").last()
        team_number = (last_team.team_number if last_team else 0) + 1

        discipline = self.get_object()
        age_method = config('AGE_CALC_REF')
        event = discipline.event

        try:
            season = event.season.split("/")[0]
            members = [
                serializer.validated_data["athlete1"],
                serializer.validated_data["athlete2"],
                serializer.validated_data["athlete3"]
                ]
            
            members = [a for a in members if a != "" and a is not None]

            member_ages = {
                member.id: athlete_age(member, age_method, season) for member in members
            }

            # the athlete with largest age will determine the category age
            oldest_member_id, max_member_age = max(
                member_ages.items(),
                key=lambda item: item[1]
            )

            if chosen_category is not None and chosen_category != "":
                categories = discipline.categories.filter(id=chosen_category)

            else:
                categories = discipline.categories.filter(gender=serializer.validated_data["gender"], 
                                                      min_age__lte=max_member_age, 
                                                      max_age__gte=max_member_age
                                                      )
            
            if list(categories) == []:
                return Response({"error": "Não existem Escalões que satisfaçam este(s) Membro(s) para o Género selecionado."
                "."}, status=status.HTTP_400_BAD_REQUEST)
            
            if len(list(categories)) > 1:
                return Response({
                    "status": "info", 
                    "message": "Existe mais que um Escalão possível para inscrever esta equipa. Selecione apenas um.",
                    "category_ids": categories.values_list("id", flat=True)}, 
                    status=status.HTTP_200_OK)
            
            base_category = categories.get()

            if base_category.max_athletes is not None and base_category.max_athletes != len(members):
                return Response({"error": f"Escalão determinado obriga a {base_category.max_athletes} Atletas, enviou {len(members)}."}, status=status.HTTP_400_BAD_REQUEST)
            
            lower_category = (
                discipline.categories
                .filter(
                    gender=base_category.gender,
                    max_age__lt=base_category.min_age
                )
                .order_by("-max_age")
                .first()
            )
            
            outside_base = []
            for member in members: 
                
                age = athlete_age(member, age_method, season) 
                
                if base_category.min_age <= age <= base_category.max_age: 
                    pass 
                else: 
                    if lower_category is not None: 
                        if lower_category.min_age <= age <= lower_category.max_age: 
                            outside_base.append(member) 
                        else: 
                            return Response(
                                {
                                    "error": "Um dos Atletas é mais novo que o permitido para o Escalão determinado para esta Equipa."
                                }, 
                                status=status.HTTP_400_BAD_REQUEST
                            )

                    if len(outside_base) > 1:
                        return Response(
                            {
                                "error": "Apenas um dos Atletas pode ser promovido do Escalão imediatamente inferior àquele determinado para esta Equipa."
                            }, 
                            status=status.HTTP_400_BAD_REQUEST
                        )
            
                min_grad = float(base_category.min_grad) if base_category.min_grad is not None and base_category.min_grad != "" else None
                max_grad = float(base_category.max_grad) if base_category.max_grad is not None and base_category.max_grad != "" else None
                grad = float(member.graduation) if member.graduation is not None and member.graduation != "" else None

                # Graduations
                if min_grad is not None and max_grad is not None:
                    if not min_grad > grad > max_grad:
                        return Response({"error": "Graduação não está dentro dos limites estipulados para o Escalão."}, status=status.HTTP_400_BAD_REQUEST)
                if max_grad is not None and grad < max_grad:
                    return Response({"error": "Graduação máxima para este Escalão não respeitada."}, status=status.HTTP_400_BAD_REQUEST)
                if min_grad is not None and grad > min_grad:
                    return Response({"error": "Graduação mínima para este Escalão não respeitada."}, status=status.HTTP_400_BAD_REQUEST)
                    
                # Weights
                if base_category.min_weight is None and base_category.max_weight is None:  # category does not have any weight limit
                    continue
                else:
                    if member.weight is None:
                        return Response({"status": "info", 
                                        "message": "O escalão disponível para este Atleta pede que adicione um peso."}, 
                                        status=status.HTTP_200_OK)
                    

                if base_category.min_weight is not None and base_category.max_weight is not None:
                    if base_category.min_weight <= member.weight <= base_category.max_weight:
                        continue
                    else:
                        return Response({"error": "Um dos Membros não tem o peso indicado para este Escalão."}, status=status.HTTP_400_BAD_REQUEST)
                if base_category.max_weight is not None:
                    if member.weight < base_category.max_weight:
                        continue
                    else:
                        return Response({"error": "Um dos Membros não tem o peso indicado para este Escalão."}, status=status.HTTP_400_BAD_REQUEST)
                if base_category.min_weight is not None:
                    if member.weight >= base_category.min_weight:
                        continue
                    else: 
                        return Response({"error": "Um dos Membros não tem o peso indicado para este Escalão."}, status=status.HTTP_400_BAD_REQUEST)

            created_team = Team.objects.create(**serializer.validated_data, 
                                               club=self.request.user, 
                                               team_number=team_number,
                                               category=base_category)
            discipline.add_team(created_team)

            return Response({"message": "Equipa adicionada a esta Modalidade!"}, status=status.HTTP_200_OK)
        except DisciplineTeam.DoesNotExist:
            return Response({"error": "Ocorreu um erro ao adicionar esta Equipa!"}, status=status.HTTP_404_NOT_FOUND)


    @action(detail=True, methods=["post"], url_path="delete_team", serializer_class=serializers.DeleteTeamSerializer)
    def delete_team(self, request, pk=None):
        serializer = serializers.DeleteTeamSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        team_id = serializer.validated_data["team_id"]

        try:
            team = Team.objects.get(id=team_id)
            team.delete()

            return Response({"message": "Equipa removida desta Modalidade."}, status=status.HTTP_200_OK)
        except Team.DoesNotExist:
            return Response({"error": "Ocorreu um erro ao remover esta Equipa."}, status=status.HTTP_404_NOT_FOUND)
    

    @action(detail=True, methods=['delete'], url_path="delete_all_teams")
    def delete_all_teams(self, request, pk=None):
        try:
            discipline = self.get_object()
        except Discipline.DoesNotExist:
            return Response(
                    {"error": "Ocorreu um erro ao remover todos as Equipas desta Modalidade. Tente mais tarde ou contacte o administrador."},
                    status=status.HTTP_200_OK
                )
        
        try:
            if request.user.role in ["superuser", "main_admin", "single_admin"]:
                teams_count = discipline.teams.count()
                # filters DisciplineTeam objects for the discipline, and delete de Tem object itself
                teams_to_remove = DisciplineTeam.objects.filter(discipline=discipline)
                for team in teams_to_remove:
                    team.team.delete()
            else:
                teams_count = discipline.teams.filter(club=request.user).count()
                teams_to_remove = DisciplineTeam.objects.filter(discipline=discipline, team__club=request.user)
                for team in teams_to_remove:
                    team.team.delete()
        except Team.DoesNotExist:
            return Response({"error": "Ocorreu um erro ao remover todos as Equipas desta Modalidade. Tente mais tarde ou contacte o administrador."}, status=status.HTTP_404_NOT_FOUND)
        
        if teams_count <= 1:
            return Response(
                {"message": f'Equipa removida de {discipline.name}.'},
                status=status.HTTP_200_OK
            )
        else:
            return Response(
                {"message": f"Removidas {teams_count} Equipas de {discipline.name}."},
                status=status.HTTP_200_OK
            )
        
        
    @action(
        detail=True,
        methods=["patch"],
        url_path="add_categories",
        serializer_class=serializers.AddCategorySerializer,
        permission_classes=[IsAuthenticated],
    )
    def update_categories(self, request, pk=None):
        """
        Adiciona múltiplos Escalões (Categories) a uma Modalidade (Discipline) dentro de um Evento.

        - Recebe uma lista de IDs de Escalões
        - Adiciona todos numa única operação
        - Não remove Escalões já associados
        """
        event = self.get_object()
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        category_ids = serializer.validated_data["category_ids"]
        categories = Category.objects.filter(id__in=category_ids)
        
        if not categories.exists():
            return Response(
                {"error": "Nenhum Escalão válido foi encontrado."},
                status=status.HTTP_404_NOT_FOUND,
            )

        event.categories.add(*categories)
        return Response(
            {
                "message": "Escalão(ões) adicionados com sucesso.",
                "added_count": categories.count(),
            },
            status=status.HTTP_200_OK,
        )


    @action(detail=True, methods=["post"], url_path="delete_category", serializer_class=serializers.AddCategorySerializer, permission_classes=[IsAuthenticated])
    def delete_category(self, request, pk=None):
        event = self.get_object()
        serializer = serializers.AddCategorySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        category_ids = serializer.validated_data["category_ids"]

        try:
            categories = Category.objects.filter(id__in=category_ids)
            for category in categories:
                event.categories.remove(category)

            return Response({"message": "Escalão(ões) removido(s) desta modalidade."}, status=status.HTTP_200_OK)
        except Category.DoesNotExist:
            return Response({"error": "Ocorreu um erro ao remover este Escalão."}, status=status.HTTP_404_NOT_FOUND)


class ActiveAnnouncementView(ListAPIView):
    serializer_class = serializers.AnnouncementSerializer
    pagination_class = None
    permission_classes = [IsAuthenticatedOrReadOnly]

    def get_queryset(self):
        return Announcement.objects.filter(is_active=True).order_by("-created_at")
    
 # return Response({
            #     "id": announcement.id,
            #     "message": announcement.message,
            #     "created_at": announcement.created_at,
            # })
