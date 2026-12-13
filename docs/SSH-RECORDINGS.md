# SSH session recordings

Every SSH session opened through q-central is recorded centrally, including terminal
output, raw input, control keys, resizes and UTC timestamps. The q-central account,
display name, Q-Box serial, target IP, start/end time and status are stored with it.
The terminal visibly announces recording before input is enabled and provides a link
to its recording. Inputs may include passwords, tokens and other secrets.

This records the q-central web SSH screen. Independent PuTTY/OpenSSH sessions to
the device, background processes and SSH connections outside q-central are outside
this scope.

## Command history versus raw input

The gateway records input before forwarding it to SSH and records output before
forwarding it to the browser. Ruwe toetsinvoer shows exactly which text and control
keys were sent, including hidden input in passwords and interactive programs.

The root Bash session receives an ephemeral startup file using an anonymous Linux
file descriptor. Its PS0 hook reports the command line Bash accepted, after history
selection and readline edits, with the working directory. This is separate from
raw keystrokes, so history-arrow commands and edited/multiline Bash commands can be
inspected without guessing from typed characters. The startup file is not installed
on the device, and a new agent release is not required (the SSH agent's existing
Python 3 and Bash are used).

This command list concerns the main interactive Bash shell. Other shells, nested
interactive programs, editor commands or a privileged user deliberately changing
shell behavior cannot be treated as a complete OS process-execution audit.
All terminal I/O remains recorded independently at the gateway. The accepted
command marker is a shell report, not a proof that a command completed successfully.

## Storage, failures and recovery

Metadata is stored in the Central database. Events are encrypted individually with
Fernet and written to /data/ssh-recordings/<id>.qrec with mode 0600 in a private
directory. Every event includes its sequence, UTC time, monotonic session offset,
event type and previous-event digest. The final digest and event count are anchored
in the database. Playback verifies authentication, ordering and the chain.

Raw I/O writes are flushed and fsynced before forwarding. If recording cannot start,
no SSH session is opened. If a later write fails or a recording limit is reached,
the SSH connection closes instead of silently continuing without recording.
Default limits are 128 MiB of event payload and 200,000 events per session; the
existing 30-minute SSH session and idle limits also apply.

On API restart, recordings still marked active are recovered from their authenticated
event prefix and marked interrupted. Original files, including partial tails, are
preserved. Damaged closed recordings fail verification instead of playing silently.
Integrity checks detect corruption and reordering; they are not an externally
anchored, immutable audit against an administrator who controls the Central server.

Defaults derive the encryption key from the existing Q_CENTRAL_SECRET_KEY using a
recording-specific derivation. Keep that key with backups. Changing it makes previous
recordings unreadable unless their original key is retained. Before first use, an
independent Fernet key can be configured with Q_CENTRAL_SSH_RECORDING_KEY.
Q_CENTRAL_SSH_RECORDING_DIR, Q_CENTRAL_SSH_RECORDING_MAX_BYTES and
Q_CENTRAL_SSH_RECORDING_MAX_EVENTS are optional overrides. Retain the existing
persistent data volume. Recordings are kept until an operator explicitly manages
their retention; there is no automatic deletion in this change.

## History, replay and export

Use SSH-opnames beside Open SSH, or the recording link in an active terminal.
Active admin/superadmin accounts may list recordings, filter by device/account,
and open a completed or recovered recording. History remains available for devices
that have since gone offline or been removed.

Replay supports play/pause, 0.5–8x speed, seeking, resize restoration, command search,
and an optional timestamped raw-input timeline. It only renders recorded output in
a read-only terminal and never opens an SSH connection or sends recorded inputs to
a Q-Box. Active sessions become available for replay after closing.

Export .cast produces asciicast v2 output with timings, output, input, resizes and
command markers. The export is plaintext and includes raw input. Recording list,
event reads and exports require current admin authorization; payloads are not
cacheable. View/export events are themselves audited.

## Deploy and verify

Deploy the q-central branch with the normal update procedure. Existing tables are
preserved; the recording table is created on API startup. No Q-Box agent release
is needed.

Open one SSH session, verify the recording notice, run whoami, use up-arrow to
repeat a command and resize the terminal. Close it and open SSH-opnames. Verify
the operator, times, Bash command entries, raw input, replay and export. Also verify
that a readonly account cannot retrieve recordings.
