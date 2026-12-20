from .models import (
    Bracket,
    BracketExcludedPerson,
    BracketGroupMember,
    Match,
    ScoringEntry,
    ScoringRound,
)
from django.db import transaction
import draw.serializers as serializers
from core.views import MultipleSerializersMixIn
from core.models import Category
from core.permissions import IsAuthenticatedOrReadOnly, IsTechnicianOrAdmin, IsTechnicianOrAdminforPOST, IsAdminRoleorHigherForGET, IsAdminRoleorHigher
from registration.serializers.base import CompactPersonSerializer, CompactTeamSerializer
from registration.serializers.serializers import ClassificationsSerializer
from registration.utils.utils import next_power_of_2
from registration.models import Person, Classification, Team
from .filters import BracketsFilters, MatchesFilters, ScoringEntriesFilters
from events.models import EventDorsal, DisciplineTeam, DisciplineMember
from django.db.models import Max
from .utils.draw_utils import (
    DEFAULT_MAX_GROUP_SIZE,
    DEFAULT_MIN_GROUP_SIZE,
    compute_group_sizes,
    generate_group_draw,
    generate_torneio_draw,
    populate_group_bracket,
    seed_registrations_by_club,
)

from django.http import HttpResponse
import io
import math
from openpyxl import Workbook
from openpyxl.styles import Font, Alignment
from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.response import Response

from drf_spectacular.utils import extend_schema

from django.utils import timezone

# Create your views here.


def get_dorsal(person, dorsals):
        if not person:
            return None
        dorsal = dorsals.get(person.id)
        return str(dorsal).zfill(3) if dorsal is not None else None


def _merge_category_bound(first, second, *, take_max):
    if first in (None, "") or second in (None, ""):
        return None
    return (max if take_max else min)((first, second), key=float)


def _merged_category_constraints(first, second):
    return {
        "min_age": first.min_age,
        "max_age": first.max_age,
        "gender": first.gender,
        "min_grad": _merge_category_bound(
            first.min_grad, second.min_grad, take_max=True
        ),
        "max_grad": _merge_category_bound(
            first.max_grad, second.max_grad, take_max=False
        ),
        "min_weight": _merge_category_bound(
            first.min_weight, second.min_weight, take_max=False
        ),
        "max_weight": _merge_category_bound(
            first.max_weight, second.max_weight, take_max=True
        ),
        "max_athletes": _merge_category_bound(
            first.max_athletes, second.max_athletes, take_max=True
        ),
    }

class BracketViewSet(MultipleSerializersMixIn, viewsets.ModelViewSet):
    queryset=Bracket.objects.all()
    serializer_class=serializers.BracketSerializer
    permission_classes = [IsAuthenticatedOrReadOnly]
    filterset_class = BracketsFilters
    pagination_class = None

    serializer_classes = {
        "create": serializers.CreateBracketSerializer,
    }

    def get_queryset(self):
        queryset = super().get_queryset()
        role = getattr(self.request.user, "role", None)
        is_admin = role in [
            "main_admin",
            "single_admin",
            "superuser",
            "technician",
        ]
        if not is_admin or self.request.method not in ["GET", "HEAD", "OPTIONS"]:
            queryset = queryset.filter(is_merge_archived=False)
        return queryset

    @extend_schema(responses=CompactPersonSerializer(many=True))
    @action(detail=True, methods=["get"], url_path="persons")
    def persons(self, request, pk=None):
        bracket = self.get_object()

        person_ids = set(
            BracketGroupMember.objects.filter(
                group__bracket=bracket
            ).values_list("person_id", flat=True)
        )
        matches = Match.objects.filter(bracket=bracket)
        person_ids.update(
            matches.exclude(contender_1__isnull=True).values_list(
                "contender_1_id", flat=True
            )
        )
        person_ids.update(
            matches.exclude(contender_2__isnull=True).values_list(
                "contender_2_id", flat=True
            )
        )
        person_ids.update(
            ScoringEntry.objects.filter(
                scoring_round__bracket=bracket,
                person__isnull=False,
            ).values_list("person_id", flat=True)
        )

        persons = Person.objects.filter(pk__in=person_ids)

        serializer = CompactPersonSerializer(persons, many=True)
        return Response(serializer.data)

    @extend_schema(responses=CompactPersonSerializer(many=True))
    @action(detail=True, methods=["get"], url_path="excluded-persons")
    def excluded_persons(self, request, pk=None):
        bracket = self.get_object()
        persons = Person.objects.filter(
            pk__in=BracketExcludedPerson.objects.filter(
                bracket=bracket
            ).values_list("person_id", flat=True)
        )
        serializer = CompactPersonSerializer(persons, many=True)
        return Response(serializer.data)
    
    @extend_schema(responses=CompactTeamSerializer(many=True))
    @action(detail=True, methods=["get"], url_path="teams")
    def teams(self, request, pk=None):
        bracket = self.get_object()
        
        teams = Team.objects.filter(
            category=bracket.category,
            disciplineteam__discipline=bracket.discipline,
        )

        serializer = CompactTeamSerializer(teams, many=True)
        return Response(serializer.data)

    @extend_schema(
        request=serializers.ReGenBracketDrawSerializer,
        # responses=serializers.GenerateDrawResponseSerializer,
    )
    @action(
        detail=True,
        methods=["post"],
        url_path="generate_bracket_draw",
        permission_classes=[IsAdminRoleorHigher]
    )
    def generate_bracket_draw(self, request, pk=None):
        bracket = self.get_object()
        if bracket.is_merge_archived:
            return Response(
                {"message": "Este escalão foi arquivado após uma fusão."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        category = bracket.category
        discipline = bracket.discipline
        bracket_draw_type = bracket.draw_type
        event = bracket.event

        serializer = serializers.ReGenBracketDrawSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        finals_size = serializer.validated_data.get("finalsSize", "")
        split_clubs = serializer.validated_data["splitClubs"]

        if bracket_draw_type == "Liga":
            if discipline.is_team:
                return Response(
                    {"message": "Os sorteios por grupos não estão disponíveis para Equipas."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            try:
                min_size = int(
                    serializer.validated_data.get("minMembersPerGroup")
                    or DEFAULT_MIN_GROUP_SIZE
                )
                max_size = int(
                    serializer.validated_data.get("maxMembersPerGroup")
                    or DEFAULT_MAX_GROUP_SIZE
                )
                if min_size < 1 or max_size < min_size:
                    raise ValueError(
                        "O tamanho mínimo e máximo dos grupos é inválido."
                    )
                removed_ids = set(serializer.validated_data.get("removed_ids", []))
                added_ids = set(serializer.validated_data.get("added_ids", []))
                existing_excluded_ids = {
                    str(person_id)
                    for person_id in BracketExcludedPerson.objects.filter(
                        bracket=bracket
                    ).values_list("person_id", flat=True)
                }
                current_bracket_person_ids = {
                    str(person_id)
                    for person_id in BracketGroupMember.objects.filter(
                        group__bracket=bracket
                    ).values_list("person_id", flat=True)
                }
                removed_ids &= current_bracket_person_ids
                excluded_for_generation = (
                    existing_excluded_ids - added_ids
                ) | removed_ids

                registrations = list(
                    DisciplineMember.objects.filter(
                        category=category,
                        discipline=discipline,
                    )
                    .select_related("person__club")
                    .order_by("id")
                )
                registrations = [
                    registration
                    for registration in registrations
                    if str(registration.person_id)
                    not in excluded_for_generation
                ]
                included_person_ids = {
                    str(registration.person_id) for registration in registrations
                }
                if added_ids:
                    additional_registrations = (
                        DisciplineMember.objects.filter(
                            discipline=discipline,
                            person_id__in=added_ids,
                        )
                        .select_related("person__club")
                        .order_by("id")
                    )
                    for registration in additional_registrations:
                        person_id = str(registration.person_id)
                        if (
                            person_id not in excluded_for_generation
                            and person_id not in included_person_ids
                        ):
                            registrations.append(registration)
                            included_person_ids.add(person_id)

                group_sizes = compute_group_sizes(
                    len(registrations),
                    min_size,
                    max_size,
                )
            except (TypeError, ValueError) as error:
                return Response(
                    {"message": str(error)},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            if not group_sizes:
                return Response(
                    {
                        "message": (
                            "Este Escalão não tem inscrições suficientes para "
                            "proceder a um sorteio por grupos."
                        )
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

            bracket_name = f"{discipline.name} {category.name} {category.gender}"
            if category.min_weight is not None:
                bracket_name += f" +{category.min_weight}kg"
            elif category.max_weight is not None:
                bracket_name += f" -{category.max_weight}kg"

            with transaction.atomic():
                bracket.delete()
                new_bracket = Bracket.objects.create(
                    name=bracket_name,
                    category=category,
                    discipline=discipline,
                    event=event,
                    draw_type=bracket_draw_type,
                )
                populate_group_bracket(
                    new_bracket,
                    registrations,
                    group_sizes,
                    split_clubs,
                )
                excluded_person_ids = (
                    existing_excluded_ids | removed_ids
                ) - included_person_ids
                valid_excluded_person_ids = Person.objects.filter(
                    pk__in=excluded_person_ids
                ).values_list("pk", flat=True)
                BracketExcludedPerson.objects.bulk_create(
                    [
                        BracketExcludedPerson(
                            bracket=new_bracket,
                            person_id=person_id,
                        )
                        for person_id in valid_excluded_person_ids
                    ]
                )

            return Response(
                {"message": "Sorteio regenerado com sucesso."},
                status=status.HTTP_200_OK,
            )

        will_go_to_scoring = False
        if bracket_draw_type == "Misto" and finals_size:
            will_go_to_scoring = True

        if discipline.is_team:
            # Retrieves all teams for the current category
            category_registrations = DisciplineTeam.objects.filter(
                team__category=category,
                discipline=discipline,
            ).order_by("id")

        else:
            # Retrieves all registrations for the current category
            category_registrations = DisciplineMember.objects.filter(
                category=category,
                discipline=discipline
            ).order_by("id")
        
        if split_clubs:
            registrations = seed_registrations_by_club(list(category_registrations), "team" if discipline.is_team else "indiv")
        else:
            registrations = list(category_registrations)
        total_players = len(registrations)

        # Categories with less than 2 registration will not take place, so proceed to the next category
        if len(registrations) < 2:
            return Response(
                    {"message": "Este Escalão não tem inscrições suficientes para proceder a um sorteio."},
                    status=status.HTTP_400_BAD_REQUEST
                 )
        
        bracket_name = f'{discipline.name} {category.name} {category.gender}'
        if category.min_weight is not None:
            bracket_name += f' +{category.min_weight}kg'
        elif category.max_weight is not None:
            bracket_name += f' -{category.max_weight}kg'

        # delete bracket to create new one (will cascade to scoring rounds and entries)
        bracket.delete()

        new_bracket = Bracket.objects.create(
                                            name=bracket_name,
                                            category=category,
                                            discipline=discipline,
                                            event=event,
                                            draw_type=bracket_draw_type
                                            )

        bracket_size = next_power_of_2(total_players)
        total_rounds = int(math.log2(bracket_size))

        if will_go_to_scoring:
            elimination_rounds = total_rounds - int(math.log2(int(finals_size)))
        else:
            elimination_rounds = total_rounds

        for round_number in range(elimination_rounds):
            round_label = total_rounds - 1 - round_number
            matches_in_round = bracket_size // (2 ** (round_number + 1))

            for match_number in range(1, matches_in_round + 1):
                Match.objects.create(
                    bracket=new_bracket,
                    round_number=round_label,
                    match_number=match_number
                )
        
        if will_go_to_scoring:

            scoring_round = ScoringRound.objects.create(
                bracket=new_bracket,
                round_number=0,
                is_final=True
            )

            if total_players > int(finals_size):
                # Link the last elimination round's matches to feed into the scoring round
                last_elim_round_label = total_rounds - elimination_rounds
                last_elim_matches = Match.objects.filter(
                    bracket=new_bracket,
                    round_number=last_elim_round_label
                )
                for match in last_elim_matches:
                    match.feeds_into_scoring = scoring_round
                    match.save()

                for i in range(int(finals_size)):
                    ScoringEntry.objects.create(scoring_round=scoring_round, entry_number=i)

            else:
                for i, reg in enumerate(registrations):
                    if discipline.is_team:
                        ScoringEntry.objects.create(scoring_round=scoring_round, team=reg.team, entry_number=i)
                    else:
                        ScoringEntry.objects.create(scoring_round=scoring_round, person=reg.person, entry_number=i)
    
        else:
            # Create 3rd place match only if there are semi-finals (4+ players)
            third_place_match = None
            if total_players >= 4:
                third_place_match = Match.objects.create(
                    bracket=new_bracket,
                    round_number=0,
                    match_number=2,
                    is_third_place=True
                )

                # Link semi-final matches to the 3rd place match so losers are advanced there
                semi_final_round = 1 
                semi_final_matches = Match.objects.filter(
                    bracket=new_bracket,
                    round_number=semi_final_round
                )
                for semi in semi_final_matches:
                    semi.loser_goes_to = third_place_match
                    semi.save()

        first_round_matches = Match.objects.filter(
            bracket=new_bracket,
            round_number=total_rounds - 1  # first round is the highest number
        ).order_by("match_number")

        real_matches_count = total_players - (bracket_size // 2)
        total_matches = len(first_round_matches)

        # Calculate evenly spread positions for real matches
        if real_matches_count > 0:
            step = total_matches / real_matches_count
            real_positions = set(int((i + 0.5) * step) for i in range(real_matches_count))
        else:
            real_positions = set()

        reg_index = 0

        for i, match in enumerate(first_round_matches):
            if i in real_positions:
                # Real match — 2 contenders
                if discipline.is_team:
                    match.team_contender_1 = registrations[reg_index].team
                else:
                    match.contender_1 = registrations[reg_index].person
                reg_index += 1
                if discipline.is_team:
                    match.team_contender_2 = registrations[reg_index].team
                else:
                    match.contender_2 = registrations[reg_index].person
                reg_index += 1
            else:
                # BYE match — 1 contender
                if discipline.is_team:
                    match.team_contender_1 = registrations[reg_index].team
                else:
                    match.contender_1 = registrations[reg_index].person
                reg_index += 1

            match.save()

        for match in first_round_matches:
            if discipline.is_team:
                if match.team_contender_1 and not match.team_contender_2:
                    match.team_winner = match.team_contender_1
                elif match.team_contender_2 and not match.team_contender_1:
                    match.team_winner = match.team_contender_2
                match.save()
                match.advance_winner()
                match.advance_loser()
            else:
                if match.contender_1 and not match.contender_2:
                    match.winner = match.contender_1
                elif match.contender_2 and not match.contender_1:
                    match.winner = match.contender_2
                match.save()
                match.advance_winner()
                match.advance_loser()
    
        return Response(
                    {"message": "Sorteio regenerado com sucesso."},
                    status=status.HTTP_200_OK
                )

    @extend_schema(parameters=[serializers.ExportBracketDrawSerializer])
    @action(
        detail=True, 
        methods=["get"], 
        url_path="export_bracket_draw", 
        permission_classes=[IsAdminRoleorHigherForGET]
    )
    def export_bracket_draw(self, request, pk=None):
        bracket = self.get_object()
        export_serializer = serializers.ExportBracketDrawSerializer(
            data=request.query_params
        )
        export_serializer.is_valid(raise_exception=True)
        download_type = export_serializer.validated_data["download_type"]
        has_groups = bracket.groups.exists()
        if download_type == "listing" and (
            bracket.draw_type != "Liga" or not has_groups
        ):
            return Response(
                {
                    "download_type": [
                        "A listagem só está disponível para escalões Liga com grupos."
                    ]
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        event = bracket.event
        discipline = bracket.discipline
        is_team = discipline.is_team

        dorsals = {
            ed.person_id: ed.dorsal
            for ed in EventDorsal.objects.filter(event=event)
        }

        wb = Workbook()
        ws = wb.active
        ws.title = bracket.name[:31]  # Excel sheet name limit

        if is_team:
            ws.column_dimensions['A'].width = 30
            ws.column_dimensions['B'].width = 30
            ws.column_dimensions['C'].width = 30
            ws.column_dimensions['D'].width = 30
            ws.column_dimensions['E'].width = 10
            ws.column_dimensions['F'].width = 10
            ws.column_dimensions['G'].width = 10
        else:
            ws.column_dimensions['A'].width = 30
            ws.column_dimensions['B'].width = 30
            ws.column_dimensions['C'].width = 10

        bold = Font(bold=True, name='Arial')
        normal = Font(name='Arial')
        center = Alignment(horizontal='center')
        row = 1
        matches = Match.objects.none()

        if has_groups:
            matches = Match.objects.filter(
                bracket=bracket,
                group__isnull=False,
            )

            for group in bracket.groups.all():
                ws.merge_cells(
                    start_row=row,
                    start_column=1,
                    end_row=row,
                    end_column=3,
                )
                ws.cell(row=row, column=1, value=f"Grupo {group.number}").font = bold
                row += 1

                if download_type == "listing":
                    group_members = group.members.select_related(
                        "person__club"
                    ).order_by("position")
                    for member in group_members:
                        person = member.person
                        ws.cell(
                            row=row,
                            column=1,
                            value=f"{person.first_name} {person.last_name}",
                        ).font = normal
                        ws.cell(
                            row=row,
                            column=2,
                            value=person.club.username,
                        ).font = normal
                        ws.cell(
                            row=row,
                            column=3,
                            value=get_dorsal(person, dorsals),
                        ).font = normal
                        row += 1
                else:
                    group_matches = group.matches.select_related(
                        "contender_1__club",
                        "contender_2__club",
                    ).order_by("match_number")

                    for match in group_matches:
                        if match.contender_1:
                            ws.cell(
                                row=row,
                                column=1,
                                value=f"{match.contender_1.first_name} {match.contender_1.last_name}",
                            ).font = normal
                            ws.cell(
                                row=row,
                                column=2,
                                value=match.contender_1.club.username,
                            ).font = normal
                            ws.cell(
                                row=row,
                                column=3,
                                value=get_dorsal(match.contender_1, dorsals),
                            ).font = normal
                        else:
                            ws.cell(row=row, column=1, value="bye").font = normal
                        row += 1

                        ws.cell(row=row, column=1, value="vs").font = bold
                        ws.cell(row=row, column=1).alignment = center
                        row += 1

                        if match.contender_2:
                            ws.cell(
                                row=row,
                                column=1,
                                value=f"{match.contender_2.first_name} {match.contender_2.last_name}",
                            ).font = normal
                            ws.cell(
                                row=row,
                                column=2,
                                value=match.contender_2.club.username,
                            ).font = normal
                            ws.cell(
                                row=row,
                                column=3,
                                value=get_dorsal(match.contender_2, dorsals),
                            ).font = normal
                        else:
                            ws.cell(row=row, column=1, value="bye").font = normal
                        row += 1

                row += 1

        elif bracket.draw_type in ("Torneio/Finais", "Misto"):

            # Regular matches ordered by round (highest first = first round) then match number
            first_round_number = Match.objects.filter(
                bracket=bracket,
            ).aggregate(m=Max('round_number'))['m']

            matches = Match.objects.filter(
                bracket=bracket,
                round_number=first_round_number,
            ).select_related(
                'contender_1__club',
                'contender_2__club',
            ).order_by('match_number')

            for match in matches:
                if not discipline.is_team:
                    # Contender 1
                    if match.contender_1:
                        ws.cell(row=row, column=1, value=f'{match.contender_1.first_name} {match.contender_1.last_name}').font = normal
                        ws.cell(row=row, column=2, value=match.contender_1.club.username).font = normal
                        ws.cell(row=row, column=3, value=get_dorsal(match.contender_1, dorsals)).font = normal
                    else:
                        ws.cell(row=row, column=1, value='bye').font = normal
                    row += 1

                    # vs row
                    ws.cell(row=row, column=1, value='vs').font = bold
                    ws.cell(row=row, column=1).alignment = center
                    row += 1

                    # Contender 2
                    if match.contender_2:
                        ws.cell(row=row, column=1, value=f'{match.contender_2.first_name} {match.contender_2.last_name}').font = normal
                        ws.cell(row=row, column=2, value=match.contender_2.club.username).font = normal
                        ws.cell(row=row, column=3, value=get_dorsal(match.contender_2, dorsals)).font = normal
                    else:
                        ws.cell(row=row, column=1, value='bye').font = normal
                    row += 1
                else:
                    # Team Contender 1
                    if match.team_contender_1:
                        ws.cell(row=row, column=1, value=match.team_contender_1.club.username).font = normal
                        ws.cell(row=row, column=2, value=f'{match.team_contender_1.athlete1.first_name} {match.team_contender_1.athlete1.last_name}').font = normal
                        ws.cell(row=row, column=3, value=f'{match.team_contender_1.athlete2.first_name} {match.team_contender_1.athlete2.last_name}').font = normal
                        if match.team_contender_1.athlete3 is not None:
                            ws.cell(row=row, column=4, value=f'{match.team_contender_1.athlete3.first_name} {match.team_contender_1.athlete3.last_name}').font = normal
                        ws.cell(row=row, column=5, value=get_dorsal(match.team_contender_1.athlete1, dorsals)).font = normal
                        ws.cell(row=row, column=6, value=get_dorsal(match.team_contender_1.athlete2, dorsals)).font = normal
                        if match.team_contender_1.athlete3 is not None:
                            ws.cell(row=row, column=7, value=get_dorsal(match.team_contender_1.athlete3, dorsals)).font = normal
                        if match.team_contender_1.athlete4 is not None:
                            ws.cell(row=row, column=8, value=f'{match.team_contender_1.athlete4.first_name} {match.team_contender_1.athlete4.last_name}').font = normal
                            ws.cell(row=row, column=9, value=get_dorsal(match.team_contender_1.athlete4, dorsals)).font = normal
                    else:
                        ws.cell(row=row, column=1, value='bye').font = normal
                    row += 1

                    # vs row
                    ws.cell(row=row, column=1, value='vs').font = bold
                    ws.cell(row=row, column=1).alignment = center
                    row += 1

                    # Team Contender 2
                    if match.team_contender_2:
                        ws.cell(row=row, column=1, value=match.team_contender_2.club.username).font = normal
                        ws.cell(row=row, column=2, value=f'{match.team_contender_2.athlete1.first_name} {match.team_contender_2.athlete1.last_name}').font = normal
                        ws.cell(row=row, column=3, value=f'{match.team_contender_2.athlete2.first_name} {match.team_contender_2.athlete2.last_name}').font = normal
                        if match.team_contender_2.athlete3 is not None:
                            ws.cell(row=row, column=4, value=f'{match.team_contender_2.athlete3.first_name} {match.team_contender_2.athlete3.last_name}').font = normal
                        ws.cell(row=row, column=5, value=get_dorsal(match.team_contender_2.athlete1, dorsals)).font = normal
                        ws.cell(row=row, column=6, value=get_dorsal(match.team_contender_2.athlete2, dorsals)).font = normal
                        if match.team_contender_2.athlete3 is not None:
                            ws.cell(row=row, column=7, value=get_dorsal(match.team_contender_2.athlete3, dorsals)).font = normal
                        if match.team_contender_2.athlete4 is not None:
                            ws.cell(row=row, column=8, value=f'{match.team_contender_2.athlete4.first_name} {match.team_contender_2.athlete4.last_name}').font = normal
                            ws.cell(row=row, column=9, value=get_dorsal(match.team_contender_2.athlete4, dorsals)).font = normal
                    else:
                        ws.cell(row=row, column=1, value='bye').font = normal
                    row += 1


        scoring = ScoringRound.objects.filter(bracket=bracket).first()
        if (
            not matches
            and scoring
            and not (has_groups and download_type == "listing")
        ):
            entries = ScoringEntry.objects.filter(scoring_round=scoring).order_by('entry_number')
            for entry in entries:
                person = entry.person if not discipline.is_team else None
                team = entry.team if discipline.is_team else None

                if person:
                    ws.cell(row=row, column=1, value=f'{person.first_name} {person.last_name}').font = normal
                    ws.cell(row=row, column=2, value=person.club.username).font = normal
                    ws.cell(row=row, column=3, value=get_dorsal(person, dorsals)).font = normal
                elif team:
                    ws.cell(row=row, column=1, value=team.club.username).font = normal
                    ws.cell(row=row, column=2, value=f'{team.athlete1.first_name} {team.athlete1.last_name}').font = normal
                    ws.cell(row=row, column=3, value=f'{team.athlete2.first_name} {team.athlete2.last_name}').font = normal
                    if team.athlete3 is not None:
                        ws.cell(row=row, column=4, value=f'{team.athlete3.first_name} {team.athlete3.last_name}').font = normal
                    ws.cell(row=row, column=5, value=get_dorsal(team.athlete1, dorsals)).font = normal
                    ws.cell(row=row, column=6, value=get_dorsal(team.athlete2, dorsals)).font = normal
                    if team.athlete3 is not None:
                        ws.cell(row=row, column=7, value=get_dorsal(team.athlete3, dorsals)).font = normal
                else:
                    ws.cell(row=row, column=1, value='TBD').font = normal
                
                row += 1

        # Stream to response
        buffer = io.BytesIO()
        wb.save(buffer)
        buffer.seek(0)

        filename = f"bracket_{bracket.name}.xlsx".replace(" ", "_")
        response = HttpResponse(
            buffer.getvalue(),
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        )
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        return response
    
    @action(
        detail=True,
        methods=["post"],
        url_path="merge_bracket",
        permission_classes=[IsTechnicianOrAdminforPOST],
    )
    def merge_bracket(self, request, pk=None):
        bracket = self.get_object()
        bracket_category = bracket.category

        serializer = serializers.MergeBracketSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        name = serializer.validated_data["name"]
        if bracket.discipline.is_team:
            return Response(
                {"error": "A fusão de escalões de equipas não é suportada."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        category = bracket.discipline.categories.filter(
            id=serializer.validated_data["category_id"]
        ).first()
        if category is None:
            return Response(
                {"error": "O escalão selecionado não pertence a esta modalidade."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if category.pk == bracket_category.pk:
            return Response(
                {"error": "Selecione um escalão diferente do escalão atual."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if bracket.is_merge_archived:
            return Response(
                {"error": "Um escalão arquivado não pode ser fundido novamente."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if bracket.discipline.hidden_categories.filter(pk=category.pk).exists():
            return Response(
                {"error": "O escalão selecionado já foi fundido anteriormente."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if (
            category.min_age != bracket_category.min_age
            or category.max_age != bracket_category.max_age
        ):
            return Response(
                {
                    "error": (
                        "Só é possível fundir escalões com os mesmos limites de idade."
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        if category.gender != bracket_category.gender:
            return Response(
                {"error": "Só é possível fundir escalões do mesmo género."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if bracket.draw_type not in ["Liga", "Misto", "Torneio/Finais"]:
            return Response(
                {"error": "O sorteio atual não permite a fusão de escalões."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        merged_constraints = _merged_category_constraints(
            bracket_category, category
        )
        merged_bracket_name = (
            f"{bracket.discipline.name} {name} {bracket_category.gender}"
        )
        if merged_constraints["min_weight"] is not None:
            merged_bracket_name += f" +{merged_constraints['min_weight']}kg"
        elif merged_constraints["max_weight"] is not None:
            merged_bracket_name += f" -{merged_constraints['max_weight']}kg"
        if len(merged_bracket_name) > 100:
            return Response(
                {
                    "error": (
                        "O nome é demasiado longo para criar o novo sorteio."
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        minimum_registrations = 3 if bracket.draw_type == "Liga" else 2
        should_be_public = bracket.public or Bracket.objects.filter(
            event=bracket.event,
            discipline=bracket.discipline,
            category=category,
            is_merge_archived=False,
            public=True,
        ).exists()

        with transaction.atomic():
            registrations = list(
                DisciplineMember.objects.filter(
                    discipline=bracket.discipline,
                    category_id__in=[bracket_category.pk, category.pk],
                    is_merge_source=False,
                )
                .select_for_update()
                .select_related("person__club")
                .order_by("id")
            )
            if len(registrations) < minimum_registrations:
                return Response(
                    {
                        "error": (
                            "Não existem inscrições suficientes para gerar o novo sorteio."
                        )
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

            merged_category = Category.objects.create(
                name=name,
                **merged_constraints,
            )
            bracket.discipline.categories.add(merged_category)
            bracket.discipline.hidden_categories.add(
                bracket_category,
                category,
            )
            registration_ids = [registration.pk for registration in registrations]
            DisciplineMember.objects.filter(
                pk__in=registration_ids
            ).update(is_merge_source=True)
            DisciplineMember.objects.bulk_create(
                [
                    DisciplineMember(
                        discipline_id=registration.discipline_id,
                        person_id=registration.person_id,
                        category=merged_category,
                        added_at=registration.added_at,
                        merged_from=registration,
                    )
                    for registration in registrations
                ]
            )

            draw_config = {
                "disciplineId": bracket.discipline_id,
                "splitClubs": serializer.validated_data.get("splitClubs", True),
                "splitFavourites": serializer.validated_data.get("splitFavourites", False),
            }
            if bracket.draw_type == "Liga":
                generate_group_draw(
                    bracket.event,
                    draw_config,
                    categories=[merged_category],
                )
            else:
                if bracket.draw_type == "Misto":
                    scoring_round = bracket.scoring_rounds.filter(
                        is_final=True
                    ).first()
                    if scoring_round:
                        finals_size = scoring_round.entries.count()
                        if finals_size:
                            draw_config["finalsSize"] = str(finals_size)

                generate_torneio_draw(
                    bracket.event,
                    draw_config,
                    misto=bracket.draw_type == "Misto",
                    categories=[merged_category],
                )
            merged_bracket = Bracket.objects.get(
                event=bracket.event,
                discipline=bracket.discipline,
                category=merged_category,
            )
            if should_be_public:
                merged_bracket.public = True
                merged_bracket.save(update_fields=["public"])
            Bracket.objects.filter(
                event=bracket.event,
                discipline=bracket.discipline,
                category_id__in=[bracket_category.pk, category.pk],
                is_merge_archived=False,
            ).update(
                is_merge_archived=True,
                merged_into=merged_bracket,
            )

        return Response(
            {"message": "Escalões fundidos com sucesso!"},
            status=status.HTTP_200_OK,
        )
    
    @action(
        detail=True,
        methods=["post"],
        url_path="officialize",
        permission_classes=[IsTechnicianOrAdminforPOST],
    )
    def officialize(self, request, pk=None):
        bracket = self.get_object()
        is_team = bracket.discipline.is_team
        third = None
        
        if bracket.draw_type == "Torneio/Finais":
            matches = Match.objects.filter(bracket=bracket).select_related(
                "winner", 
                "contender_1", 
                "contender_2", 
                "team_winner", 
                "team_contender_1", 
                "team_contender_2"
            )

            final = matches.filter(round_number=0, match_number=1).first()
            third_place_match = matches.filter(round_number=0, is_third_place=True).first()
            if is_team:
                if not final or not final.team_winner:
                    return Response({"error": "Ainda não existe um vencedor para este Escalão! Termine todas as partidas."}, status=400)

                if third_place_match and not third_place_match.team_winner:
                    return Response({"error": "Ainda não existe um terceiro classificado para este Escalão!"}, status=400)

                # Derive podium
                first = final.team_winner
                second = final.team_contender_1 if final.team_contender_2 == first else final.team_contender_2
                if third_place_match:
                    third = third_place_match.team_winner
            else:
                if not final or not final.winner:
                    return Response({"error": "Ainda não existe um vencedor para este Escalão! Termine todas as partidas."}, status=400)
                
                if third_place_match and not third_place_match.winner:
                    return Response({"error": "Ainda não existe um terceiro classificado para este Escalão!"}, status=400)

                # Derive podium
                first = final.winner
                second = final.contender_1 if final.contender_2 == first else final.contender_2
                if third_place_match:
                    third = third_place_match.winner

        elif bracket.draw_type == "Misto":
            scoring_entries = ScoringEntry.objects.filter(scoring_round__bracket=bracket).select_related("person", "team")

            rank_1 = scoring_entries.filter(rank=1).first()
            rank_2 = scoring_entries.filter(rank=2).first()
            if rank_1 is None or rank_2 is None:
                return Response({"error": "Ainda não existe um vencedor para este Escalão! Termine todas as partidas."}, status=400)

            if is_team:
                first = scoring_entries.filter(rank=1).first().team
                second = scoring_entries.filter(rank=2).first().team
                check_third = scoring_entries.filter(rank=3).first()
                if check_third is not None:
                    third = check_third.team
            else:
                first = scoring_entries.filter(rank=1).first().person
                second = scoring_entries.filter(rank=2).first().person
                check_third = scoring_entries.filter(rank=3).first()
                if check_third is not None:
                    third = check_third.person
        elif bracket.draw_type == "Liga":
            if is_team:
                return Response(
                    {"error": "A oficialização de Ligas de Equipas não é suportada."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            registrations = list(
                BracketGroupMember.objects.filter(group__bracket=bracket)
                .select_related("person", "group")
                .order_by("group__number", "position")
            )
            matches = list(
                Match.objects.filter(bracket=bracket)
                .select_related(
                    "contender_1",
                    "contender_2",
                    "winner",
                    "kataresult",
                    "kumiteresult",
                )
                .order_by("match_number")
            )

            if not registrations or not matches:
                return Response(
                    {"error": "Este Escalão não tem inscrições ou partidas para oficializar."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            standings = {}
            for registration in registrations:
                person_id = registration.person_id
                standings.setdefault(
                    person_id,
                    {
                        "person": registration.person,
                        "wins": 0,
                        "score_difference": 0,
                        "group_number": registration.group.number,
                        "position": registration.position,
                    },
                )

            for match in matches:
                if (
                    match.winner_id is None
                    or match.winner_id
                    not in (match.contender_1_id, match.contender_2_id)
                    or match.contender_1_id not in standings
                    or match.contender_2_id not in standings
                ):
                    return Response(
                        {
                            "error": "Termine todas as partidas da Liga antes de oficializar este Escalão."
                        },
                        status=status.HTTP_400_BAD_REQUEST,
                    )

                standings[match.winner_id]["wins"] += 1

                kumite_result = getattr(match, "kumiteresult", None)
                kata_result = getattr(match, "kataresult", None)
                if kumite_result is not None:
                    score_1 = kumite_result.points_contender_1
                    score_2 = kumite_result.points_contender_2
                elif kata_result is not None:
                    score_1 = kata_result.flags_contender_1
                    score_2 = kata_result.flags_contender_2
                else:
                    score_1 = score_2 = 0

                score_difference = score_1 - score_2
                standings[match.contender_1_id]["score_difference"] += (
                    score_difference
                )
                standings[match.contender_2_id]["score_difference"] -= (
                    score_difference
                )

            def rank_tied_participants(participant_ids):
                if len(participant_ids) < 2:
                    return participant_ids

                tied_ids = set(participant_ids)
                head_to_head_wins = {person_id: 0 for person_id in tied_ids}
                for match in matches:
                    if (
                        match.contender_1_id in tied_ids
                        and match.contender_2_id in tied_ids
                    ):
                        head_to_head_wins[match.winner_id] += 1

                grouped_by_head_to_head = {}
                for person_id, head_to_head_wins_count in head_to_head_wins.items():
                    grouped_by_head_to_head.setdefault(
                        head_to_head_wins_count, []
                    ).append(person_id)

                if len(grouped_by_head_to_head) == 1:
                    return sorted(
                        participant_ids,
                        key=lambda person_id: (
                            -standings[person_id]["score_difference"],
                            standings[person_id]["group_number"],
                            standings[person_id]["position"],
                        ),
                    )

                ranked_ids = []
                for head_to_head_wins_count in sorted(
                    grouped_by_head_to_head, reverse=True
                ):
                    tied_group = grouped_by_head_to_head[
                        head_to_head_wins_count
                    ]
                    ranked_ids.extend(rank_tied_participants(tied_group))
                return ranked_ids

            grouped_by_wins = {}
            for person_id, standing in standings.items():
                grouped_by_wins.setdefault(standing["wins"], []).append(person_id)

            ranked_ids = []
            for wins in sorted(grouped_by_wins, reverse=True):
                ranked_ids.extend(
                    rank_tied_participants(grouped_by_wins[wins])
                )

            ranked_people = [standings[person_id]["person"] for person_id in ranked_ids]
            first = ranked_people[0]
            second = ranked_people[1] if len(ranked_people) > 1 else None
            third = ranked_people[2] if len(ranked_people) > 2 else None
        else:
            return Response(
                {"error": "Este tipo de sorteio não pode ser oficializado."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # reset if mistake
        Classification.objects.filter(bracket=bracket).delete()

        if is_team:
            Classification.objects.create(bracket=bracket, team=first, place=1)
            if second is not None:
                Classification.objects.create(bracket=bracket, team=second, place=2)
            if third is not None:
                Classification.objects.create(bracket=bracket, team=third, place=3)
        else:
            Classification.objects.create(bracket=bracket, person=first, place=1)
            if second is not None:
                Classification.objects.create(bracket=bracket, person=second, place=2)
            if third is not None:
                Classification.objects.create(bracket=bracket, person=third, place=3)

        serializer = ClassificationsSerializer(
            Classification.objects.filter(bracket=bracket).order_by("place"),
            many=True
        )

        bracket.officialized_at = timezone.now()
        bracket.save(update_fields=["officialized_at"])

        return Response(serializer.data)



class MatchViewSet(MultipleSerializersMixIn, viewsets.ModelViewSet):
    queryset = Match.objects.select_related(
        'bracket__event',
        'contender_1',
        'contender_2',
        'winner',
        'kataresult',
        'kumiteresult',
    ).order_by("created_at")
    serializer_class=serializers.MatchSerializer
    permission_classes = [IsAuthenticatedOrReadOnly]
    filterset_class = MatchesFilters
    pagination_class = None

    serializer_classes = {
        "create": serializers.CreateMatchSerializer,
        "update": serializers.UpdateMatchSerializer,
        "partial_update": serializers.UpdateMatchSerializer
    }

    def get_queryset(self):
        queryset = super().get_queryset()
        role = getattr(self.request.user, "role", None)
        is_admin = role in [
            "main_admin",
            "single_admin",
            "superuser",
            "technician",
        ]
        if not is_admin or self.request.method not in ["GET", "HEAD", "OPTIONS"]:
            queryset = queryset.filter(bracket__is_merge_archived=False)
        return queryset

    def get_serializer_context(self):
        context = super().get_serializer_context()
        bracket_id = self.request.query_params.get("bracket")
        if bracket_id:
            from .models import Bracket
            bracket = Bracket.objects.select_related("event").filter(id=bracket_id).first()
            if bracket:
                event = bracket.event
                context["dorsals"] = {
                    ed.person_id: ed.dorsal
                    for ed in EventDorsal.objects.filter(event=event)
                }
        
        return context

    def perform_update(self, serializer):
        instance = serializer.save()
        if instance.ongoing and instance.is_final and instance.winner != None:
            instance.ongoing = False
            instance.save()
        if instance.ongoing:
            instance.set_ongoing()

    @action(
        detail=True,
        methods=["patch"],
        url_path="set_winner",
        permission_classes=[IsTechnicianOrAdmin],
        serializer_class=serializers.PatchMatchWinnerSerializer
    )
    def set_winner(self, request, pk=None):
        match = self.get_object()

        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        winner_number = serializer.validated_data["winner"]

        try:
            match.set_winner(winner_number)
        except ValueError as e:
            return Response({"error": str(e)}, status=400)
        
        # if final, auto goes to not ongoing
        if match.round_number == 0 and match.match_number == 1:
            match.ongoing = False
            match.save()

        if match.bracket.discipline.is_team:
            winner = match.team_winner.id
        else:
            winner = match.winner.id
        return Response({
            "success": True,
            "match_id": match.id,
            "winner": winner,
            "state": match.ongoing,
            "is_final": match.round_number == 0 and match.match_number == 1,
            "is_third_place": match.is_third_place,
            "discipline": match.bracket.discipline.name,
            "category": f"{match.bracket.category.name} {match.bracket.category.gender}"
        })

    @action(
        detail=True,
        methods=["patch"],
        url_path="advance_match",
        permission_classes=[IsTechnicianOrAdmin],
        serializer_class=serializers.AdvanceMatchSerializer
    )
    def advance_match(self, request, pk=None):
        current_match = self.get_object()

        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        next_match_id = serializer.validated_data["next_match_id"]

        try:
            next_match = Match.objects.get(id=next_match_id, bracket=current_match.bracket)
        except Match.DoesNotExist:
            return Response({"error": "Match not found in this bracket."}, status=404)

        # if the provided match is a BYE, walk forward until we find one with both contenders
        ordered_matches = list(
            Match.objects.filter(bracket=current_match.bracket)
            .order_by("-round_number", "match_number")  # mirrors frontend ordering
        )

        if not next_match.contender_1 or not next_match.contender_2:
            start_index = next((i for i, m in enumerate(ordered_matches) if m.id == next_match.id), None)
            next_match = None
            if start_index is not None:
                for m in ordered_matches[start_index + 1:]:
                    if m.contender_1 and m.contender_2:
                        next_match = m
                        break

        if not next_match:
            return Response({"error": "No valid next match found."}, status=404)

        current_match.ongoing = False
        current_match.save(update_fields=["ongoing"])
        next_match.set_ongoing()

        return Response({
            "success": True,
            "next_match_id": next_match.id,
        })

    @action(
        detail=True,
        methods=["patch"],
        url_path="track_back_match",
        permission_classes=[IsTechnicianOrAdmin],
        serializer_class=serializers.PreviousMatchSerializer
    )
    def track_back_match(self, request, pk=None):
        current_match = self.get_object()

        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        prev_match_id = serializer.validated_data["prev_match_id"]

        try:
            prev_match = Match.objects.get(id=prev_match_id, bracket=current_match.bracket)
        except Match.DoesNotExist:
            return Response({"error": "Match not found in this bracket."}, status=404)

        if prev_match.contender_1 == None and prev_match.contender_2 == None:
            return Response({
            "error": "Partida anterior não tem pelo menos um dos competidores definidos. Conclua as partidas das rondas anteriores!"
        }, status=404)

        current_match.ongoing = False
        current_match.save(update_fields=["ongoing"])
        prev_match.set_ongoing()

        return Response({
            "success": True,
            "prev_match_id": prev_match.id,
        })


class ScoringEntryViewSet(MultipleSerializersMixIn, viewsets.ModelViewSet):
    queryset = ScoringEntry.objects.select_related(
        'scoring_round__bracket__event',
        'scoring_round__bracket',
        "person",
        "scoring_result",
    ).order_by("created_at")
    serializer_class=serializers.ScoringEntrySerializer
    permission_classes = [IsAuthenticatedOrReadOnly]
    filterset_class = ScoringEntriesFilters
    pagination_class = None

    serializer_classes = {
        "create": serializers.CreateMatchSerializer,
        "update": serializers.UpdateScoringEntrySerializer,
        "partial_update": serializers.UpdateScoringEntrySerializer
    }

    def get_queryset(self):
        queryset = super().get_queryset()
        role = getattr(self.request.user, "role", None)
        is_admin = role in [
            "main_admin",
            "single_admin",
            "superuser",
            "technician",
        ]
        if not is_admin or self.request.method not in ["GET", "HEAD", "OPTIONS"]:
            queryset = queryset.filter(
                scoring_round__bracket__is_merge_archived=False
            )
        return queryset

    def get_serializer_context(self):
        context = super().get_serializer_context()
        bracket_id = self.request.query_params.get("bracket")
        if bracket_id:
            from .models import Bracket
            bracket = Bracket.objects.select_related("event").filter(id=bracket_id).first()
            if bracket:
                event = bracket.event
                context["dorsals"] = {
                    ed.person_id: ed.dorsal
                    for ed in EventDorsal.objects.filter(event=event)
                }
        
        return context

    def perform_update(self, serializer):
        instance = serializer.save()
        if instance.ongoing:
            instance.set_ongoing()
