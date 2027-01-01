#!/bin/bash
# Sourced by the privileged installers. Credentials stay off argv and stdout.
configure_alpaca() (
    local key value
    local secrets
    secrets=$(mktemp -d /run/quant-alpaca.XXXXXXXX)
    trap 'rm -rf -- "$secrets"' EXIT
    for key in APCA_API_KEY_ID APCA_API_SECRET_KEY; do
        if [[ -s /etc/quant/$key ]]; then
            install -m 0600 "/etc/quant/$key" "$secrets/$key"
        else
            read -r -s -p "Alpaca paper account $key: " value </dev/tty
            echo >&2
            [[ $value =~ ^[A-Za-z0-9_-]+$ ]]
            printf '%s\n' "$value" > "$secrets/$key"
            unset value
        fi
    done
    local identity=User=quant
    if [[ ${2:-} == fresh ]]; then identity=DynamicUser=yes; fi
    systemd-run --quiet --wait --pipe --collect -p "$identity" -p ProtectHome=yes \
        -p ProtectSystem=strict -p NoNewPrivileges=yes \
        -p "LoadCredential=APCA_API_KEY_ID:$secrets/APCA_API_KEY_ID" \
        -p "LoadCredential=APCA_API_SECRET_KEY:$secrets/APCA_API_SECRET_KEY" \
        "$1/bin/python" -I -B -m quant.alpaca
    install -d -m 0700 /etc/quant
    install -m 0600 "$secrets"/APCA_API_* /etc/quant/
    rm -rf -- "$secrets"
    trap - EXIT
)
