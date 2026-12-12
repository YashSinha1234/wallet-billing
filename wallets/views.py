from django.conf import settings
from django.utils.crypto import constant_time_compare
from rest_framework import status
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from . import services
from .models import RechargeTransaction, Wallet
from .serializers import (
    LedgerEntrySerializer,
    RechargeCallbackSerializer,
    RechargeCreateSerializer,
    RechargeSerializer,
    WalletSerializer,
)


class WalletView(APIView):
    def get(self, request):
        wallet = Wallet.objects.get(user=request.user)
        return Response(WalletSerializer(wallet).data)


class LedgerView(APIView):
    def get(self, request):
        wallet = Wallet.objects.get(user=request.user)
        entries = wallet.entries.all()[:100]
        return Response(LedgerEntrySerializer(entries, many=True).data)


class RechargeListCreateView(APIView):
    def get(self, request):
        qs = RechargeTransaction.objects.filter(user=request.user)[:100]
        return Response(RechargeSerializer(qs, many=True).data)

    def post(self, request):
        serializer = RechargeCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        recharge = services.initiate_recharge(request.user, serializer.validated_data["amount"])
        return Response(RechargeSerializer(recharge).data, status=status.HTTP_201_CREATED)


class RechargeCallbackView(APIView):
    """Stand-in for the payment gateway's webhook.

    Not user-authenticated (the gateway has no user token); it is protected by a
    shared secret in the X-Webhook-Secret header instead.
    """

    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        supplied = request.headers.get("X-Webhook-Secret", "")
        if not constant_time_compare(supplied, settings.MOCK_WEBHOOK_SECRET):
            raise PermissionDenied("Invalid webhook secret.")

        serializer = RechargeCallbackSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            recharge, credited = services.process_recharge_callback(
                serializer.validated_data["reference"], serializer.validated_data["status"]
            )
        except RechargeTransaction.DoesNotExist:
            raise NotFound("Unknown recharge reference.")

        return Response(
            {"reference": recharge.reference, "status": recharge.status, "credited": credited}
        )
