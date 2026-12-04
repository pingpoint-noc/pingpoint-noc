#!/bin/sh
# Make an OpenWrt access point or router (25.x, apk) report to the NOC: SNMP v1/v2c read-only for the NOC's address only,
# syslog over UDP, and (optional) the NOC's SSH key so the web terminal can sign in without a password.
# Run on the device as root. Safe to repeat.
#
#   NOC_IP=<address of the NOC> SNMP_COMMUNITY=<a long random string> [NOC_SSH_PUBKEY='ssh-ed25519 AAAA...'] sh openwrt-setup.sh
#
# Then in the NOC: python -m tools.add_device --id <id> --name "<name>" --ip <device ip> --type ap --snmp --community <the same string>
# (the community goes in the NOC's database and on the device only; never in this repository). The public key is shown in
# Settings > Targets > Terminal over SSH.
set -eu
: "${NOC_IP:?set NOC_IP to the address of the NOC}"
: "${SNMP_COMMUNITY:?set SNMP_COMMUNITY to a long random string}"
SYSLOG_PORT="${SYSLOG_PORT:-514}"

if [ -n "${NOC_SSH_PUBKEY:-}" ]; then
    mkdir -p /etc/dropbear
    grep -qF "$NOC_SSH_PUBKEY" /etc/dropbear/authorized_keys 2> /dev/null || echo "$NOC_SSH_PUBKEY" >> /etc/dropbear/authorized_keys
    chmod 600 /etc/dropbear/authorized_keys
fi

uci set system.@system[0].log_ip="$NOC_IP"
uci set system.@system[0].log_port="$SYSLOG_PORT"
uci set system.@system[0].log_proto=udp
uci commit system
/etc/init.d/log restart

apk update > /dev/null 2>&1 || true
apk add snmpd
cat > /etc/config/snmpd << CFG
config agent
	option agentaddress 'UDP:161'
config com2sec noc
	option secname 'noc'
	option source '$NOC_IP'
	option community '$SNMP_COMMUNITY'
config group noc_v1
	option group 'noc_ro'
	option version 'v1'
	option secname 'noc'
config group noc_v2c
	option group 'noc_ro'
	option version 'v2c'
	option secname 'noc'
config access noc_access
	option group 'noc_ro'
	option context 'none'
	option version 'any'
	option level 'noauth'
	option prefix 'exact'
	option read 'all'
	option write 'none'
	option notify 'none'
config view all
	option viewname 'all'
	option type 'included'
	option oid '.1'
CFG
chmod 600 /etc/config/snmpd
/etc/init.d/snmpd enable
/etc/init.d/snmpd restart
logger -t pingpoint "configured to report to the NOC"
echo "Done: SNMP (read-only, only from $NOC_IP), syslog to $NOC_IP:$SYSLOG_PORT${NOC_SSH_PUBKEY:+, NOC SSH key}."
