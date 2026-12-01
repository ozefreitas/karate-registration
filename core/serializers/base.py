from rest_framework import serializers
from core.models import User, SignupToken, RequestedAcount, RequestPasswordReset, Notification, MonthlyPaymentPlan, MemberValidationRequest, FeedbackData
from events.serializers import CompactEventsSerializer
from registration.serializers.base import CompactPersonSerializer
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError

class CompactUserSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ["id", "username", "email"]

class MonthlyPaymentPlanSerializer(serializers.ModelSerializer):
    class Meta:
        model = MonthlyPaymentPlan
        fields = "__all__"
        read_only_fields = ("club_user",)

    def validate(self, attrs):
        instance = self.instance

        if instance and instance.is_default:
            if "is_default" in attrs and attrs["is_default"] is False:
                raise serializers.ValidationError({
                    "is_default": "Tem de haver um Plano como padrão."
                })

        return attrs


class CreateMonthlyPaymentPlanSerializer(serializers.ModelSerializer):
    class Meta:
        model = MonthlyPaymentPlan
        exclude = ["club_user"]


class RequestedAcountSerializer(serializers.ModelSerializer):
    class Meta:
        model = RequestedAcount
        fields = "__all__"


class MemberValidationRequestSerializer(serializers.ModelSerializer):
    person = CompactPersonSerializer()
    requested_by = CompactUserSerializer()
    member_birth_date = serializers.SerializerMethodField()

    class Meta:
        model = MemberValidationRequest
        exclude = ["reviewed_by"]
    
    def get_member_birth_date(self, obj):
        return obj.person.birth_date


class CreateMemberValidationRequestSerializer(serializers.ModelSerializer):
    class Meta:
        model = MemberValidationRequest
        fields = ["message", "person", "request_type", "file"]

    def validate(self, attrs):
        person = attrs.get("person")
        request_type = attrs.get("request_type")

        if person and person.is_validated and request_type == "verify":
            raise serializers.ValidationError(
                {"person": "Este Membro já está validado!"}
            )

        return attrs


class PatchMemberValidationRequestSerializer(serializers.ModelSerializer):
    class Meta:
        model = MemberValidationRequest
        fields = ["status", "admin_comment", "request_type"]


class GenerateTokenSerializer(serializers.ModelSerializer):
    class Meta:
        model = SignupToken
        fields = ["username", "alive_time"]


class TokenSerializer(serializers.Serializer):
    token = serializers.UUIDField()


class LogoutResponseSerializer(serializers.Serializer):
    detail = serializers.CharField()


class JWTLoginSerializer(serializers.Serializer):
    username = serializers.CharField()
    password = serializers.CharField()


class JWTRefreshSerializer(serializers.Serializer):
    refresh = serializers.CharField(required=False, write_only=True)


class JWTAccessSerializer(serializers.Serializer):
    access = serializers.CharField(read_only=True)


class UsernameSerializer(serializers.Serializer):
    username = serializers.CharField()


class RegisterUserSerializer(serializers.ModelSerializer):
    """Will check for the tohen authenticity, expiration and usage before creating an user acount"""
    token = serializers.UUIDField()
    password = serializers.CharField(write_only=True)

    class Meta:
        model = User
        fields = ["first_name", "last_name", "email", "username", "password", "token"]

    def validate(self, data):
        try:
            token = SignupToken.objects.get(token=data['token'], is_used=False)
        except SignupToken.DoesNotExist:
            raise serializers.ValidationError("Invalid or used token.")

        if token.is_expired():
            raise serializers.ValidationError("Token has expired.")

        data['username'] = token.username
        data['token_obj'] = token
        return data
    
    def create(self, validated_data):
        user = User.objects.create_user(
            username=validated_data['username'],
            first_name=validated_data.get('first_name'),
            last_name=validated_data.get('last_name'),
            email=validated_data.get('email'),
            password=validated_data['password']
        )
        validated_data['token_obj'].is_used = True
        validated_data['token_obj'].save()
        return user


class PasswordRequestsSerializer(serializers.ModelSerializer):
    club_user = CompactUserSerializer()

    class Meta:
        model = RequestPasswordReset
        fields = "__all__"


class RequestPasswordResetSerializer(serializers.Serializer):
     username_or_email = serializers.CharField(write_only=True)


class RequestPasswordResetResponseSerializer(serializers.Serializer):
    message = serializers.CharField()


class PasswordSerializer(serializers.Serializer):
    password = serializers.CharField(write_only=True)
    password2 = serializers.CharField(write_only=True)


class PasswordResetConfirmResponseSerializer(serializers.Serializer):
    success = serializers.BooleanField()


class PasswordRecoveryURLSerializer(serializers.Serializer):
    url = serializers.CharField()


class ChangePasswordSerializer(serializers.Serializer):
    old_password = serializers.CharField(write_only=True)
    new_password = serializers.CharField(write_only=True)
    new_password2 = serializers.CharField(write_only=True)

    def validate(self, attrs):
        user = self.context["request"].user

        if not user.check_password(attrs["old_password"]):
            raise serializers.ValidationError(
                {"old_password": "A palavra-passe atual está incorreta."}
            )
        if attrs["new_password"] != attrs["new_password2"]:
            raise serializers.ValidationError(
                {"new_password2": "As palavras-passe não coincidem!"}
            )
        if attrs["old_password"] == attrs["new_password"]:
            raise serializers.ValidationError(
                {"new_password": "A nova palavra-passe tem de ser diferente da atual."}
            )
        try:
            validate_password(attrs["new_password"], user)
        except DjangoValidationError as error:
            raise serializers.ValidationError({"new_password": list(error.messages)})

        return attrs


class ProfileSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        exclude = ["password", ]


class NotificationsSerializer(serializers.ModelSerializer):
    target_event = CompactEventsSerializer()
    class Meta:
        model = Notification
        fields = "__all__"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["club_user"].queryset = User.objects.filter(role__in=["free_club", "subed_club"])


class NotificationsResponseSerializer(serializers.Serializer):
    response = NotificationsSerializer(many=True)
    total = serializers.IntegerField()


class CurrentSeasonSerializer(serializers.Serializer):
    season = serializers.CharField()

class CreateNotificationsSerializer(serializers.ModelSerializer):

    REGISTRATION_TYPES = {
        Notification.TYPE.REGISTRATIONS_CLOSING,
        Notification.TYPE.REGISTRATIONS_CLOSE,
        Notification.TYPE.OPEN_REGISTRATIONS,
        Notification.TYPE.DRAW_AVAILABLE,
        Notification.TYPE.DRAW_PATCHED,
        Notification.TYPE.CLASSIFICATIONS_AVAILABLE,
        Notification.TYPE.RATE_EVENT,
    }
        
    class Meta:
        model = Notification
        exclude = ["request_acount"]
    
    def validate(self, attrs):
        notification_type = attrs.get("type")

        if (
            notification_type in self.REGISTRATION_TYPES
            and not attrs.get("target_event")
        ):
            raise serializers.ValidationError({
                "target_event": "An event must be provided for registration-related notifications."
            })

        return attrs


class AllUsersNotificationsSerializer(serializers.ModelSerializer):
    class Meta:
        model = Notification
        exclude = ["club_user"]


class FeedbackSerializer(serializers.ModelSerializer):
    class Meta:
        model = FeedbackData
        exclude = ["created_at"]

        
class CreateFeedbackSerializer(serializers.ModelSerializer):
    class Meta:
        model = FeedbackData
        exclude = ["id", "created_at", "club_user"]


class SearchResultSerializer(serializers.Serializer):
    type = serializers.CharField()
    id = serializers.CharField()
    title = serializers.CharField()
    # subtitle = serializers.CharField(required=False, allow_blank=True)
    # url = serializers.CharField()
    rank = serializers.FloatField()
 
 
class SearchResponseSerializer(serializers.Serializer):
    results = SearchResultSerializer(many=True)
 