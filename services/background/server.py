"""Serve picture-free backgrounds on a separate host with BACKGROUND_ADMIN_TOKEN."""

from services.picture.server import Origin


class BackgroundApp(Origin):
    kind = "background"
    prefix = "/b/"
    token_env = "BACKGROUND_ADMIN_TOKEN"
    actions = {"counters", "purge"}


app = BackgroundApp(".run")
put = app.put
serve = app.serve
