from decimal import Decimal

from rest_framework import serializers

from .models import User


class RegisterSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, min_length=4)
    rate_per_minute = serializers.DecimalField(
        max_digits=8, decimal_places=2, required=False, min_value=Decimal("0.01")
    )

    class Meta:
        model = User
        fields = ["id", "username", "password", "role", "rate_per_minute"]

    def validate(self, attrs):
        role = attrs.get("role", User.Role.USER)
        rate = attrs.get("rate_per_minute")
        if role == User.Role.PROVIDER and rate is None:
            raise serializers.ValidationError(
                {"rate_per_minute": "Providers must set a per-minute rate."}
            )
        if role == User.Role.USER and rate is not None:
            raise serializers.ValidationError(
                {"rate_per_minute": "Only providers have a per-minute rate."}
            )
        return attrs

    def create(self, validated_data):
        return User.objects.create_user(**validated_data)


class ProviderSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ["id", "username", "rate_per_minute"]
