from django.urls import reverse
from functools import wraps
from django.http import HttpResponseForbidden
from agent.models import Agent

def valid_bot_id_required(view_func):
    @wraps(view_func)
    def _wrapped_view(request, *args, **kwargs):
        bot_id = request.GET.get('bot_id')
        if bot_id and Agent.objects.filter(bot_id=bot_id, is_active=False).exists():
            return view_func(request, *args, **kwargs)
        else:
            response = HttpResponseForbidden("Access denied: Invalid bot_id.")
            response['Refresh'] = f'3; url={reverse("agent:agent_portal")}'
            return response
    return _wrapped_view