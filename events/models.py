from django.db import models
from django.utils.text import slugify
from django.core.exceptions import ValidationError
from django.utils import timezone
from django.conf import settings
from django.contrib.postgres.search import SearchVectorField
from django.contrib.postgres.indexes import GinIndex

from core.constants import EVENT_TYPES, SEASONS

# Create your models here.

class Event(models.Model):

    id = models.SlugField(primary_key=True, unique=True, max_length=100, blank=True)
    name = models.CharField("Nome", max_length=99)
    location = models.CharField("Local", max_length=99)
    season = models.CharField("Época", choices=SEASONS, max_length=15)
    start_registration = models.DateField("Início das inscrições", null=True, blank=True)
    end_registration = models.DateField("Fim das inscrições", null=True, blank=True)
    retifications_deadline = models.DateField("Fim do periodo de retificações", null=True, blank=True)
    event_date = models.DateField("Dia da prova")
    description = models.TextField("Descrição", blank=True, null=True)
    custody = models.CharField("Tutela", max_length=99, null=True, blank=True)
    email_contact = models.EmailField("Email", null=True, blank=True)
    contact = models.PositiveIntegerField("Contacto", null=True, blank=True)
    individuals = models.ManyToManyField("registration.Person", related_name='general_events', blank=True)
    has_registrations = models.BooleanField(default=False)
    has_categories = models.BooleanField(default=False)
    encounter_type = models.CharField("Estágio", choices=EVENT_TYPES, max_length=24, blank=True, default=EVENT_TYPES["comp"])
    rating = models.IntegerField("Avaliação", default=0)
    file = models.FileField(upload_to="events/info/", null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_events'
    )
    search_vector = SearchVectorField(null=True, blank=True)

    class Meta:
        indexes = [GinIndex(fields=["search_vector"])]

    # def clean(self):
    #     super().clean()

    def save(self, *args, **kwargs):
        # self.full_clean()

        # if self.event_date < datetime.date.today():
        #     raise ValidationError({"date_error": "Não pode criar Eventos para dias passados."})
        
        if not self.id:  # Auto-generate slug only if not set
            self.id = slugify(f"{self.name} {self.season}")

        super().save(*args, **kwargs)

    def __str__(self):
        return '{} {}'.format(self.name, self.season)
    

class Discipline(models.Model):
    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name='disciplines')
    name = models.CharField("Nome", max_length=100)
    is_team = models.BooleanField(default=False)
    is_coach = models.BooleanField(default=False)
    
    individuals = models.ManyToManyField(
        "registration.Person",
        through="DisciplineMember",
        related_name="disciplines_indiv",
        blank=True
    )
    
    teams = models.ManyToManyField(
        "registration.Team", 
        through="DisciplineTeam", 
        related_name='disciplines_team', 
        blank=True
    )

    categories = models.ManyToManyField(
        "core.category", 
        related_name='event_categories', 
        blank=True
    )
    hidden_categories = models.ManyToManyField(
        "core.Category",
        related_name="hidden_in_disciplines",
        blank=True,
    )

    def add_member(self, person, category):
        DisciplineMember.objects.get_or_create(
            discipline=self,
            person=person,
            category=category,
            is_merge_source=False,
        )
    
    def add_team(self, team):
        DisciplineTeam.objects.get_or_create(
            discipline=self,
            team=team
        )

    def clean(self):
        if self.is_team == True and self.is_coach == True:
            raise ValidationError({"error": "Disciplines may not be for coaches and teams at the same time."})
        
        super().clean()

    def save(self, *args, **kwargs):
        self.full_clean()

        super().save(*args, **kwargs)

    def __str__(self):
        return '{} {}'.format(self.event.name, self.name)
    

class DisciplineMember(models.Model):
    discipline = models.ForeignKey("Discipline", on_delete=models.CASCADE)
    person = models.ForeignKey("registration.Person", on_delete=models.CASCADE)
    category = models.ForeignKey("core.Category", on_delete=models.CASCADE, null=True, blank=True)
    added_at = models.DateTimeField(default=timezone.now)
    is_merge_source = models.BooleanField(default=False)
    merged_from = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="merged_copies",
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["discipline", "person"],
                condition=models.Q(is_merge_source=False),
                name="unique_active_discipline_member",
            )
        ]

    def __str__(self):
        return '{} - {} -> {} {}'.format(self.discipline.event.name, self.discipline.name, self.person.first_name, self.person.last_name)


class DisciplineTeam(models.Model):
    discipline = models.ForeignKey("Discipline", on_delete=models.CASCADE)
    team = models.ForeignKey("registration.Team", on_delete=models.CASCADE)
    added_at = models.DateTimeField(default=timezone.now)

    class Meta:
        unique_together = ('discipline', 'team') 
    
    def __str__(self):
        return '{} - {} -> {}'.format(self.discipline.event.name, self.discipline.name, self.team)


class EventDorsal(models.Model):
    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="dorsals")
    person = models.ForeignKey("registration.Person", on_delete=models.CASCADE, related_name="dorsals")
    dorsal = models.IntegerField("Dorsal", null=True, blank=True)

    class Meta:
        unique_together = [("event", "person"), ("event", "dorsal")]
    
    def __str__(self):
        return 'Dorsal of {} {} for the {} Event'.format(self.person.first_name, self.person.last_name, self.event.name)


class Announcement(models.Model):
    message = models.TextField()
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)