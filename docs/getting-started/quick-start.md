# Quick start

The first start is two steps: `docker compose up -d`, then the setup wizard in the browser. When the wizard
finishes, the mail server runs and the manager has checked it technically. There is no second command on the host,
no variable to set and no confirmation to tick.

You need Docker Engine with the Docker Compose plugin.

## Start the stack

```bash
git clone https://github.com/Gill-Bates/dms-manager.git
cd dms-manager/docker
docker compose up -d
```

Start the stack from the `docker/` directory. The Compose file uses the image `docker.cirrio.de/dms-manager:latest`; to
build it yourself, see [Build the image](installation.md#build-the-image).

No mail server file, domain, host name, TLS mode or version is needed for this. The DMS version and its image digest
come with the released manager and are fixed in the Compose file; you never enter them.

- The manager starts after the root start script (`image-init`) and is available on `http://127.0.0.1:8000/`. Only the loopback address publishes the
  manager port; the image listens on all interfaces inside the container.
- DMS does not start yet: the settings it reads do not exist until the wizard has written them. The wizard's last step
  asks the executor to start it. Until the executor reports DMS as running, the wizard shows *Starting Mail Server*;
  then it runs its checks.

!!! note "DMS runs only after the wizard"
    `docker compose ps` reports the container as healthy as soon as the manager answers. The mail ports stay closed
    until the wizard has finished and DMS has started inside the container. Run no command other than
    `docker compose up -d` for this.

## Sign in and run the wizard

Open `http://127.0.0.1:8000/` and sign in as `admin` with the initial password from `docker logs dms-manager`
(see [Initial administrator](first-steps.md#initial-administrator)). Then run the
[setup wizard](first-steps.md#setup-wizard).

## Next steps

- [First steps](first-steps.md): the initial administrator, the wizard and how to see that it worked.
- [Installation](installation.md): building the image, directories, rights and existing installations.
