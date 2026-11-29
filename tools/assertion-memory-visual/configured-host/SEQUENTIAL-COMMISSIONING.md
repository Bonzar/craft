# Fresh dedicated Visual unit commissioning (v1)

The trusted image provisioner renders `sequential_fresh_unit.template(lane)`
and installs its fixed root-owned drop-in under /etc/systemd/system. It must
verify the effective unit after all drop-ins: exact immutable runtime/current
entry, both conditions, control-group kill with final SIGKILL, no socket
activation and no other service owning the fixed IPv4 loopback listener. The
drop-in is for an empty dedicated host, never an in-place unit replacement.

Use the existing protected Visual receiver and the existing zero-argument
restart helper, not a new stop grant. The trusted receiver passes
`bind_empty_inverse(lane, fixed_restart=...)` as its existing optional
`stop_and_verify` callback to the first-start draft's
`runtime_joint.activate_verified`. Runtime controls remain fixed; the lane
and helper come from provisioned receiver context, never the release request.
The callback runs under the original Visual deploy lock after the durable
inverse removes both release pointers. It refuses a false or ambiguous
systemd result or anything other than connection refusal on the fixed port.
The journal remains pending on failure; no state or database path is changed.

The installed ordinary receiver has no ability to publish this drop-in or
wire its callback. A trusted fresh-host provisioning lane has to include the
reviewed receiver code and render the drop-in before accepting artifacts. The
test supplies simulated manager/address witnesses; it does not attest a
live systemd or a specific provider host. No live configuration is implied.
