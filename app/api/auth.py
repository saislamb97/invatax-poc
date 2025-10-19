# api/auth.py
from rest_framework.authentication import BaseAuthentication
from rest_framework import exceptions
from user.models import ApiClient

class ApiKeyAuthentication(BaseAuthentication):
    keyword = "Api-Key"

    def authenticate(self, request):
        auth = request.headers.get("Authorization", "")
        if not auth.startswith(f"{self.keyword} "):
            return None
        key = auth.split(" ", 1)[1].strip()
        try:
            client = ApiClient.objects.get(api_key=key, is_active=True)
        except ApiClient.DoesNotExist:
            raise exceptions.AuthenticationFailed("Invalid or inactive API key.")
        # You can return (client.user, client) or (AnonymousUser, client); choose what your app expects
        return (client.user, client)
