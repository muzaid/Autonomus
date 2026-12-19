# NEXUS local node

A small agent that runs on your own computer and lets NEXUS agents work with folders you choose:

- list folders and read text files;
- create **new** files (never overwrite) in folders you mark writable;
- run Python in a disposable, offline Docker sandbox (each run needs human approval in NEXUS).

The node only connects **out** to NEXUS (HTTPS polling). It opens no port and accepts no inbound
connections.

## Install and pair

Requirements: Python 3.11+. Docker is optional; without it, `code.run` is not offered.

```powershell
cd apps/local-node
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
```

1. In NEXUS, open **Local Nodes**, enter a device name and choose **Create pairing code**. The code works
   once and expires after 15 minutes.
2. On the device, pair it and choose the folders to offer. Add `:rw` to offer creating new files:

   ```powershell
   .\.venv\Scripts\python -m nexus_node pair --server https://your-nexus-host --code ABCD-EFGH-JKLM --share docs=C:\Users\me\Documents\Shared --share drafts=C:\Users\me\Drafts:rw
   ```

   The command prints the device fingerprint and the server fingerprint.
3. In NEXUS, compare the device fingerprint shown on the page with the one the device printed. Then choose
   the capabilities and folders to grant (you can grant less than the device offers), re-enter your
   password, and choose **Approve device**.
4. Start the node:

   ```powershell
   .\.venv\Scripts\python -m nexus_node run
   ```

Other commands:

- `python -m nexus_node status` shows the pairing state, fingerprint and current grants.
- `python -m nexus_node share NAME=PATH[:rw]` offers another folder. An administrator still has to grant
  it.
- `--allow fs.list,fs.read` at pairing time limits what the device offers at all.

The configuration and the device private key live in `%APPDATA%\nexus-node` (or `~/.config/nexus-node`),
or in the folder given by `--home` or `NEXUS_NODE_HOME`. The private key never leaves the device. Deleting
that folder un-pairs the device locally; revoke it in NEXUS as well.

## What the device checks before running anything

Every job must pass all of these checks on the device, whatever the server says:

1. **Signature:** the job is signed with the server key pinned at pairing.
2. **Addressing:** the job is addressed to this node.
3. **Expiry:** the job has not expired.
4. **Single use:** its nonce has never been seen before (replays are refused).
5. **Capability:** the tool matches the capability, and the capability is both granted in the job and
   enabled on this device.
6. **Folder:** the folder is shared locally, points to the same place the server granted, and is writable
   if the job writes.

File operations then resolve the real path, following symlinks and junctions, and refuse anything outside
the folder. They also refuse absolute paths, drive letters, `..`, `~`, NUL bytes and `:` (alternate data
streams). Writes use exclusive create, so an existing file is never replaced.

The result is returned with a completion receipt signed by the device key. NEXUS accepts it only from the
device holding the lease, and only before the lease expires.

## Revocation

In NEXUS you can **pause** a node (no new jobs), **quarantine** it (cancel every lease and refuse its
requests; releasing it needs a password) or **revoke** it (permanent). A revoked or quarantined device gets
`403` on its next request, and `run` stops.

## Sandbox for `code.run`

The code runs with `docker run --rm --network none --read-only --cap-drop ALL --security-opt
no-new-privileges --user 65534:65534 --memory 256m --cpus 1 --pids-limit 64`, a 16 MB `noexec` tmpfs, and
no host folders mounted. The time limit is the smaller of the requested timeout and the server's limit.
There is no fallback without a sandbox.

## Tests

From `apps/api`, run `.\.venv\Scripts\python -m pytest`. It includes `apps/local-node/tests`. The end-to-end
protocol tests in `apps/api/tests/security/test_local_nodes.py` drive this agent against the API.
