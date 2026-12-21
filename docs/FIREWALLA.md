# Firewalla and private client access

Use the QNAP's intended NAS VLAN address for the only published port, TCP
8443 by default. Leave the host bind at loopback until the operator has approved
and verified the exact LAN address. Neither app port, the internal projection
listener (9443), nor databases should be published. No WAN port-forward or
public DNS is required for BrewStack.

| Source | Allow to the NAS | Deny |
| --- | --- | --- |
| Trusted/admin LAN | BrewStack HTTPS; separate approved QNAP admin ports | Unneeded services |
| Staff VLAN | BrewStack HTTPS only | QNAP administration and other NAS services |
| Approved WireGuard peers | BrewStack HTTPS and trusted internal DNS | Other NAS ports unless separately required |
| Guest, IoT and WAN | None | BrewStack, QNAP administration, storage |

Keep NAS and untrusted clients on separate routed VLANs. Firewalla cannot
enforce rules on traffic that stays within a shared L2 network; use a dedicated
NAS VLAN or enforce any same-segment policy at the host/switch. Use equivalent
IPv6 policy or avoid advertising a BrewStack address over IPv6 until you've
tested the rules. With AP7, map the intended staff, guest and IoT SSIDs to
their explicit VLANs, and confirm each test client is on the expected network.

Use [Firewalla Custom DNS Rules](https://help.firewalla.com/hc/en-us/articles/4570608120979-Firewalla-DNS-Services)
for the exact CRM and Forecast browser names on the trusted resolver. Send
those names to the QNAP VLAN address. Keep the third name for the Docker
network alias only. Permit approved VPN peers to resolve the same browser
names; test on Android using cellular with the VPN on and off and on macOS
over trusted Wi-Fi. Private/Secure DNS clients must use the trusted resolver
for these names; do not disable TLS checks or bypass a certificate warning.
Deploy your trusted private CA using your normal device management, or
provision externally trusted certificates through DNS validation. Monitor renewal;
keep private keys off public shares. Trust the certificate chain on each device.

Allow only separately reviewed outbound destinations: DNS to your chosen
resolver, image pulls from approved registries from the NAS during operator
maintenance, optional Loyverse HTTPS only from the designated worker, and
optional approved email/integration endpoints only when configured. Bridge
membership does not make a destination allowlist. For NATed Docker egress,
Firewalla may see the NAS address rather than the sending container, so verify
flows and enforce container-specific egress at the host or a restricted proxy
where necessary.

Before cutting over, preserve recovery access from one trusted administrative
device. Check port availability and QNAP/QuFirewall policy, and test the table
from each segment, including an external connection. Test after reboot and
certificate renewal. The rules and host behavior remain unverified until
tested on the physical NAS. See [Firewalla rule precedence and local network
controls](https://help.firewalla.com/hc/en-us/articles/360008521833-Manage-Rules),
[WireGuard profiles](https://help.firewalla.com/hc/en-us/articles/1500004087521-WireGuard-VPN-Server-Configuration),
and [Container Station 3](https://www.qnap.com/en/how-to/tutorial/article/how-to-use-container-station-3).
