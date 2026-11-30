# Use the in-memory keyring when Live autologin has no default collection.
aipe_secret_service() {
    gdbus call --session --timeout 5 --dest org.freedesktop.secrets \
        --object-path /org/freedesktop/secrets --method "$@"
}
if [ -n "${DBUS_SESSION_BUS_ADDRESS:-}" ] &&
    [ "$(aipe_secret_service org.freedesktop.Secret.Service.ReadAlias default 2>/dev/null)" = "(objectpath '/',)" ]; then
    aipe_secret_service org.freedesktop.Secret.Service.SetAlias default \
        /org/freedesktop/secrets/collection/session >/dev/null 2>&1 || :
fi
unset -f aipe_secret_service
