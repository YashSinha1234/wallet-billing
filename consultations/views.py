from django.db.models import Q
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from common.exceptions import DomainError

from . import services
from .models import Session
from .serializers import SessionCreateSerializer, SessionSerializer


class SessionViewSet(viewsets.ViewSet):
    """Thin HTTP layer. All the rules live in consultations.services."""

    permission_classes = [IsAuthenticated]

    def _mine(self, request):
        return Session.objects.select_related("user", "provider").filter(
            Q(user=request.user) | Q(provider=request.user)
        )

    def _respond(self, session, code=status.HTTP_200_OK):
        session.refresh_from_db()
        return Response(SessionSerializer(session).data, status=code)

    def _visible_or_404(self, request, pk):
        # Hide sessions that belong to other people rather than admitting they exist.
        if not self._mine(request).filter(pk=pk).exists():
            raise NotFound("Session not found.")

    def list(self, request):
        return Response(SessionSerializer(self._mine(request), many=True).data)

    def retrieve(self, request, pk=None):
        try:
            session = self._mine(request).get(pk=pk)
        except (Session.DoesNotExist, ValueError):
            raise NotFound("Session not found.")
        return Response(SessionSerializer(session).data)

    def create(self, request):
        if request.user.role != "USER":
            raise PermissionDenied("Only users can book sessions.")
        body = SessionCreateSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        session = services.create_session(request.user)
        provider_id = body.validated_data.get("provider_id")
        if provider_id is not None:
            services.assign_session(session.pk, request.user, provider_id)
        return self._respond(session, status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"])
    def assign(self, request, pk=None):
        self._visible_or_404(request, pk)
        body = SessionCreateSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        provider_id = body.validated_data.get("provider_id")
        if provider_id is None:
            raise DomainError("provider_id is required.")
        return self._respond(services.assign_session(pk, request.user, provider_id))

    @action(detail=True, methods=["post"])
    def accept(self, request, pk=None):
        self._visible_or_404(request, pk)
        return self._respond(services.accept_session(pk, request.user))

    @action(detail=True, methods=["post"])
    def reject(self, request, pk=None):
        self._visible_or_404(request, pk)
        return self._respond(services.reject_session(pk, request.user))

    @action(detail=True, methods=["post"])
    def cancel(self, request, pk=None):
        self._visible_or_404(request, pk)
        return self._respond(services.cancel_session(pk, request.user))

    @action(detail=True, methods=["post"])
    def start(self, request, pk=None):
        self._visible_or_404(request, pk)
        return self._respond(services.start_session(pk, request.user))

    @action(detail=True, methods=["post"])
    def end(self, request, pk=None):
        self._visible_or_404(request, pk)
        return self._respond(services.end_session(pk, request.user))

    @action(detail=True, methods=["post"])
    def bill(self, request, pk=None):
        self._visible_or_404(request, pk)
        return self._respond(services.bill_session(pk, request.user))
