from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from rest_framework import serializers
from core.models import Profile, User


class UserDetailSerializer(serializers.Serializer):
    id = serializers.IntegerField(read_only=True)
    username = serializers.CharField(read_only=True)
    email = serializers.EmailField(read_only=True)
    role = serializers.CharField(read_only=True)
    tier = serializers.CharField(read_only=True)
    first_name = serializers.CharField(required=False)
    last_name = serializers.CharField(required=False)
    profile_image = serializers.ImageField(source="profile.image", required=False)
    contact = serializers.IntegerField(source="profile.contact", required=False)
    bio = serializers.CharField(source="profile.bio", required=False, allow_blank=True)
    email_contact = serializers.EmailField(
        source="profile.email_contact",
        required=False,
        allow_null=True,
        allow_blank=True,
    )
    cellphone_number = serializers.IntegerField(
        source="profile.cellphone_number",
        required=False,
    )
    address = serializers.CharField(
        source="profile.address",
        required=False,
        allow_null=True,
        allow_blank=True,
    )

    def update(self, instance, validated_data):
        profile_data = validated_data.pop("profile", {})
        user_fields = []
        for field in ("first_name", "last_name"):
            if field in validated_data:
                setattr(instance, field, validated_data[field])
                user_fields.append(field)
        if user_fields:
            instance.save(update_fields=user_fields)

        profile = instance.profile
        profile_fields = []
        for field, value in profile_data.items():
            setattr(profile, field, value)
            profile_fields.append(field)
        if profile_fields:
            profile.save(update_fields=profile_fields)

        return instance


class ChildAccountUpdateSerializer(UserDetailSerializer):
    username = serializers.CharField(required=False)
    email = serializers.EmailField(required=False, allow_blank=True)
    first_name = serializers.CharField(required=False, allow_blank=True)
    last_name = serializers.CharField(required=False, allow_blank=True)
    role = serializers.ChoiceField(choices=User.Role.choices, required=False)
    tier = serializers.ChoiceField(choices=User.Tier.choices, required=False)

    def validate_username(self, value):
        if (
            value in {"SKIPortugal", "ozefreitas"}
            and value != self.instance.username
        ):
            raise serializers.ValidationError(
                "Este nome de utilizador está reservado."
            )
        return value

    @transaction.atomic
    def update(self, instance, validated_data):
        profile_data = validated_data.pop("profile", {})
        user_fields = (
            "username",
            "email",
            "first_name",
            "last_name",
            "role",
            "tier",
        )
        previous_user_values = {}
        for field in user_fields:
            if field in validated_data:
                previous_user_values[field] = getattr(instance, field)
                setattr(instance, field, validated_data[field])

        profile = Profile.objects.get(club=instance)
        previous_profile_values = {}
        for field, value in profile_data.items():
            previous_profile_values[field] = getattr(profile, field)
            setattr(profile, field, value)

        try:
            if previous_user_values:
                instance.full_clean()
            if profile_data:
                profile.full_clean()
            if previous_user_values:
                instance.save()
            if previous_profile_values:
                profile.save()
        except DjangoValidationError as error:
            for field, value in previous_user_values.items():
                setattr(instance, field, value)
            for field, value in previous_profile_values.items():
                setattr(profile, field, value)
            errors = (
                error.message_dict
                if hasattr(error, "message_dict")
                else error.messages
            )
            raise serializers.ValidationError(errors) from error

        return instance


class UsersSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ["id", "username", "role", "tier", "email"]


class CompactUsersSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ["id", "username", "role"]


class UsersResponseSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    username = serializers.CharField()
    email = serializers.EmailField()
    role = serializers.CharField()