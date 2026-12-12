from rest_framework import serializers

from .models import Session


class SessionSerializer(serializers.ModelSerializer):
    user = serializers.CharField(source="user.username", read_only=True)
    provider = serializers.CharField(source="provider.username", read_only=True, default=None)
    ended_summary = serializers.SerializerMethodField()

    class Meta:
        model = Session
        fields = [
            "id",
            "user",
            "provider",
            "status",
            "rate_per_minute",
            "billed_minutes",
            "total_billed",
            "talk_seconds",
            "ended_by",
            "end_reason",
            "ended_summary",
            "created_at",
            "assigned_at",
            "accepted_at",
            "started_at",
            "ended_at",
        ]

    def get_ended_summary(self, obj):
        if not obj.ended_by:
            return None
        if obj.ended_by == Session.EndedBy.SYSTEM:
            return f"system : {obj.get_end_reason_display()}"
        return obj.ended_by


class SessionCreateSerializer(serializers.Serializer):
    # Optional shortcut: create and assign in one call.
    provider_id = serializers.IntegerField(required=False)
