import os
import subprocess
import pathlib
import sys
import shutil
from tornado import web

c = get_config()  # noqa

sys.path.insert(0, os.path.dirname(__file__))
import schedule

c.JupyterHub.authenticator_class = 'nativeauthenticator.NativeAuthenticator'

# Allow anyone to sign-up without approval
c.NativeAuthenticator.open_signup = False

# Allow all signed-up users to login
c.Authenticator.allow_all = True

# Allowed admins
admin = os.environ.get("JUPYTERHUB_ADMIN")
if admin:
    c.Authenticator.admin_users = [admin]

from dockerspawner import DockerSpawner
import os

class CustomDockerSpawner(DockerSpawner):
    @property
    def cert_alt_names(self):
        names = super().cert_alt_names
        custom_domain = os.environ.get("CUSTOM_DOMAIN")
        if custom_domain:
            names.append(f"DNS:{custom_domain}")
        return names

c.JupyterHub.spawner_class = CustomDockerSpawner

c.ConfigurableHTTPProxy.should_start = False
c.ConfigurableHTTPProxy.api_url = 'https://proxy:8001'

c.JupyterHub.internal_ssl = True

c.DockerSpawner.image = os.environ['DOCKER_NOTEBOOK_IMAGE']
c.DockerSpawner.remove_containers = True
c.DockerSpawner.mem_limit = os.environ.get('DOCKER_SPAWN_MEM_LIMIT', '32G')
c.JupyterHub.log_level = 10

c.JupyterHub.hub_ip = '0.0.0.0'
c.JupyterHub.hub_connect_ip = 'jupyterhub'
c.DockerSpawner.network_name = os.environ['DOCKER_NETWORK_NAME']
c.JupyterHub.internal_certs_location = os.environ['INTERNAL_SSL_PATH']
c.JupyterHub.recreate_internal_certs = False
trusted_names = ["DNS:jupyterhub", "DNS:proxy"]
custom_domain = os.environ.get("CUSTOM_DOMAIN")
if custom_domain:
    trusted_names.append(f"DNS:{custom_domain}")
c.JupyterHub.trusted_alt_names = trusted_names

notebook_dir = os.environ.get("DOCKER_NOTEBOOK_DIR", "/home/jovyan/work")
c.DockerSpawner.notebook_dir = notebook_dir

# Create user directories on host before spawning

# Get the host path - /data in container maps to ./volume on host
# We need to use the absolute path on the host for Docker mounts
host_data_dir = os.environ.get('HOST_DATA_DIR', '/data')
# Bulk storage on the HDD, shared read-write by all users
shared_dir = os.environ.get("HOST_SHARED_DIR", "/shared")

def create_dir_hook(spawner):
    """Create user directory on host before spawning container"""
    username = spawner.user.name

    if not spawner.user.admin:
        try:
            booked = schedule.is_booked_today(username)
        except Exception as e:
            spawner.log.error("Schedule sheet unreachable: %s", e)
            booked = None
        if not booked:
            msg = (f"You are not booked on the schedule for {schedule.today():%A, %d %B %Y}."
                   if booked is False else "Could not read the booking schedule, please try again later.")
            # HTTPError is relayed to the user as-is; other exceptions become a generic 500.
            err = web.HTTPError(403, msg)
            err.jupyterhub_message = msg  # what the spawn-pending page displays
            raise err

    # User notebook directory
    user_dir = pathlib.Path(f"/data/jupyterhub-user-{username}")
    user_dir.mkdir(parents=True, exist_ok=True)

    subprocess.run(['chown', '-R', '1000:1000', str(user_dir)], check=False)
    subprocess.run(['chmod', '775', str(user_dir)], check=False)

    # Shared bulk storage (mounted at /shared inside the hub).
    # Not recursive: the tree grows to hundreds of GB and this runs on every spawn.
    for path in ("/shared", "/shared/ollama-models"):
        pathlib.Path(path).mkdir(parents=True, exist_ok=True)
        subprocess.run(['chown', '1000:1000', path], check=False)
        subprocess.run(['chmod', '775', path], check=False)

c.Spawner.pre_spawn_hook = create_dir_hook

# Mount a directory on the host to the notebook user's notebook directory in the container
# Note: This must be the actual host path, not the path inside jupyterhub container
c.DockerSpawner.mounts = [
    {'source': f'{host_data_dir}/jupyterhub-user-{{username}}', 'target': notebook_dir, 'type': 'bind'},
    # Nested under notebook_dir so it shows up in the Jupyter file browser,
    # which is rooted at notebook_dir and cannot see siblings.
    {'source': shared_dir, 'target': f'{notebook_dir}/shared', 'type': 'bind'},
]

c.DockerSpawner.environment = {
    "OLLAMA_MODELS": f"{notebook_dir}/shared/ollama-models",
    "OLLAMA_HOST": "127.0.0.1:11434",
}

# Persist hub data on volume mounted inside container
c.JupyterHub.cookie_secret_file = "/data/jupyterhub_cookie_secret"
c.JupyterHub.db_url = "sqlite:////data/jupyterhub.sqlite"

# Selectable user environments via Docker images
c.DockerSpawner.allowed_images = [
    "quay.io/jupyterhub/singleuser:5.4",
    "jupyterhub-nvidia-tensorflow:latest",
    "jupyterhub-nvidia-pytorch:latest",
    "xcurvnubaim/jupyterhub-images-alphatauri:latest",
    "xcurvnubaim/jupyterhub-bolzano:latest",
    "xcurvnubaim/jupyterhub-crux:latest"
]

# Image labels for better UX
image_labels = {
    "quay.io/jupyterhub/singleuser:5.4": "JupyterHub Single User (Default)",
    "jupyterhub-nvidia-tensorflow:latest": "NVIDIA TensorFlow 25.02",
    "jupyterhub-nvidia-pytorch:latest": "NVIDIA PyTorch 26.01",
    "xcurvnubaim/jupyterhub-images-alphatauri:latest": "JupyterHub Images Alphatauri (Experimental)",
    "xcurvnubaim/jupyterhub-bolzano:latest": "Bolzano - ML & EDA (Python 3.12, CUDA 13.1, VS Code)",
    "xcurvnubaim/jupyterhub-crux:latest": "Crux - Ollama (Python 3.12, CUDA 13.1, VS Code, Ollama)"
}

def get_options_form(spawner):
    """Generate form for image selection"""
    default_image = os.environ["DOCKER_NOTEBOOK_IMAGE"]
    
    options_html = ""
    for image in c.DockerSpawner.allowed_images:
        label = image_labels.get(image, image)
        selected = 'selected="selected"' if image == default_image else ''
        options_html += f'<option value="{image}" {selected}>{label}</option>\n'
    
    return f"""
    <label for="image">Select Image:</label>
    <select name="image" class="form-control">
        {options_html}
    </select>
    """

c.DockerSpawner.options_form = get_options_form

def options_from_form(options_form_data):
    """Process form data and configure spawner based on selected image"""
    options = {}
    
    # Get selected image from form
    image = options_form_data.get('image', [os.environ['DOCKER_NOTEBOOK_IMAGE']])[0]
    options['image'] = image
    
    return options

c.DockerSpawner.options_from_form = options_from_form

c.DockerSpawner.extra_host_config = {
    "shm_size": "2g"  # Shared memory is a specific part of the RAM used by processes to communicate with each other quickly.
}

# Enable GPU support via environment variable
enable_gpu = os.environ.get('ENABLE_GPU', '0') == '1'

if enable_gpu:
    c.DockerSpawner.extra_host_config.update({
        "device_requests": [
            {
                "driver": "nvidia",
                "count": -1,  # Use all available GPUs
                "capabilities": [["gpu"]],
            }
        ]
    })
    print("GPU support enabled for spawned containers.")
else:
    print("Running in CPU-only mode. Set ENABLE_GPU=1 to enable GPU support.")

# Idle culler configuration
c.JupyterHub.load_roles = [
    {
        "name": "jupyterhub-idle-culler-role",
        "scopes": [
            "list:users",
            "read:users:activity",
            "read:servers",
            "delete:servers",
            # "admin:users", # if using --cull-users
        ],
        # assignment of role's permissions to:
        "services": ["jupyterhub-idle-culler-service"],
    },
    {
        "name": "schedule-enforcer-role",
        "scopes": ["list:users", "read:users", "read:servers", "delete:servers"],
        "services": ["schedule-enforcer"],
    },
]

c.JupyterHub.services = [
    {
        "name": "jupyterhub-idle-culler-service",
        "command": [
            sys.executable, 
            "-m", "jupyterhub_idle_culler", 
            "--timeout=3600", # Shutdown after 1 hour of inactivity
            "--ssl-enabled=true",
            f"--internal-certs-location={os.environ['INTERNAL_SSL_PATH']}"
        ],
    },
    {
        # Stops servers of non-admin users who are not booked today (checks every 5 min)
        "name": "schedule-enforcer",
        "command": [sys.executable, os.path.join(os.path.dirname(__file__), "schedule.py")],
        # Managed services don't inherit the hub's environment
        "environment": {"SCHEDULE_SHEET_ID": schedule.SHEET_ID},
    },
]