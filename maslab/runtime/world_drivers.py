"""Declarative, Run-scoped services behind the world gateway."""
from maslab.app.registry import RegistryError
from maslab.app.world_mounts import MOUNT_NAME_RE
from maslab.runtime.docker_exec_service import DockerExecService, validate_docker
from maslab.runtime.http_api_service import HttpApiService, validate_http


def validate_services_config(raw, *, mounts=(), groups=None, agent_names=None):
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise RegistryError("world.services 必须是对象")
    services = {}
    for name, cfg in raw.items():
        if (not isinstance(name, str) or not MOUNT_NAME_RE.fullmatch(name)
                or name in {"db", "help"} or name in mounts):
            raise RegistryError("world.services 名称不合法、保留或与挂载重名")
        if not isinstance(cfg, dict):
            raise RegistryError(f"world.services.{name} 必须是对象")
        kind = cfg.get("type")
        if kind == "docker_exec":
            validate = validate_docker
        elif kind == "http_api":
            validate = validate_http
        else:
            raise RegistryError(f"world.services.{name}.type 仅支持 docker_exec 或 http_api")
        services[name] = validate(cfg, groups=groups, agent_names=agent_names)
    return services


def build_service(name, config, *, run_dir, runner=None, opener=None, secret_resolver=None):
    if config["type"] == "docker_exec":
        return DockerExecService(name, config, run_dir=run_dir, runner=runner)
    if config["type"] == "http_api":
        return HttpApiService(name, config, run_dir=run_dir, opener=opener, secret_resolver=secret_resolver)
    raise RegistryError("未知的外部服务类型")


def teardown_services(run_dir, world_config, *, runner=None):
    # Deletion must work even if staged handler code or seed data is no longer present.
    services = validate_services_config(world_config.get("services"), mounts=world_config.get("mounts") or ())
    for name, config in services.items():
        build_service(name, config, run_dir=run_dir, runner=runner).teardown()
