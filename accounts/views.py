from rest_framework import generics, status
from rest_framework.authtoken.models import Token
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from .models import User
from .serializers import ProviderSerializer, RegisterSerializer


class RegisterView(generics.GenericAPIView):
    serializer_class = RegisterSerializer
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        token, _ = Token.objects.get_or_create(user=user)
        data = dict(serializer.data)
        data["token"] = token.key
        return Response(data, status=status.HTTP_201_CREATED)


class ProviderListView(generics.ListAPIView):
    serializer_class = ProviderSerializer
    queryset = User.objects.filter(role=User.Role.PROVIDER).order_by("id")
    pagination_class = None
