#!/usr/bin/env python3
"""Watch Oracle Cloud (OCI) for VM.Standard.A1.Flex capacity.

Default mode only *checks* capacity via the Compute Capacity Report API
(CreateComputeCapacityReport) for every availability domain in the home
region. It never creates anything unless --launch is given explicitly.

Exit codes:
  0  capacity found (and, with --launch, instance created or already exists)
  2  fatal error (auth / permission / bad config) - fix before retrying
  3  no capacity found within the run

Credentials come from the standard OCI config file (~/.oci/config).
Nothing secret is printed.
"""

import argparse
import json
import os
import sys
import time
import urllib.request

SHAPE = "VM.Standard.A1.Flex"
DEFAULT_OCPUS = 2.0
DEFAULT_MEMORY_GBS = 12.0
DEFAULT_DISPLAY_NAME = "a1-flex-2-12"


def log(event, **fields):
    print(json.dumps({"event": event, **fields}, ensure_ascii=False), flush=True)


def status_of(shape_availability):
    """Return the availability status string from a report entry."""
    status = getattr(shape_availability, "availability_status", None)
    if status is None and isinstance(shape_availability, dict):
        status = shape_availability.get("availability_status") or shape_availability.get(
            "availability-status"
        )
    return str(status) if status is not None else "UNKNOWN"


def any_available(statuses):
    return any(s == "AVAILABLE" for s in statuses)


def notify(message):
    """Optional webhook notification (Slack/Discord style JSON)."""
    url = os.environ.get("NOTIFY_WEBHOOK_URL", "").strip()
    if not url:
        return
    body = json.dumps({"text": message, "content": message}).encode()
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            log("notify_sent", status=resp.status)
    except Exception as exc:  # notification failure must not kill the watch
        log("notify_failed", error=type(exc).__name__)


def build_clients(config_file, profile):
    import oci  # imported lazily so --self-test works without the SDK

    config = oci.config.from_file(config_file, profile)
    oci.config.validate_config(config)
    identity = oci.identity.IdentityClient(config)
    compute = oci.core.ComputeClient(config)
    network = oci.core.VirtualNetworkClient(config)
    return config, identity, compute, network


def list_ads(identity, tenancy_id):
    resp = identity.list_availability_domains(compartment_id=tenancy_id)
    return [ad.name for ad in resp.data]


def check_ad(compute, tenancy_id, ad, ocpus, memory_gbs):
    import oci

    details = oci.core.models.CreateComputeCapacityReportDetails(
        compartment_id=tenancy_id,
        availability_domain=ad,
        shape_availabilities=[
            oci.core.models.CreateCapacityReportShapeAvailabilityDetails(
                instance_shape=SHAPE,
                instance_shape_config=oci.core.models.CapacityReportInstanceShapeConfig(
                    ocpus=ocpus, memory_in_gbs=memory_gbs
                ),
            )
        ],
    )
    resp = compute.create_compute_capacity_report(details)
    statuses = [status_of(sa) for sa in (resp.data.shape_availabilities or [])]
    return statuses


def existing_instance(compute, compartment_id, display_name):
    resp = compute.list_instances(compartment_id=compartment_id, display_name=display_name)
    for inst in resp.data:
        if inst.lifecycle_state not in ("TERMINATED", "TERMINATING"):
            return inst
    return None


def a1_usage(compute, compartment_id):
    """Total OCPU/memory of live A1 instances (Always Free is a shared pool)."""
    resp = compute.list_instances(compartment_id=compartment_id)
    ocpus = memory = 0.0
    for inst in resp.data:
        if inst.shape != SHAPE or inst.lifecycle_state in ("TERMINATED", "TERMINATING"):
            continue
        cfg = inst.shape_config
        if cfg is not None:
            ocpus += cfg.ocpus or 0.0
            memory += cfg.memory_in_gbs or 0.0
    return ocpus, memory


def find_image(compute, compartment_id, os_name):
    resp = compute.list_images(
        compartment_id=compartment_id,
        shape=SHAPE,
        operating_system=os_name,
        sort_by="TIMECREATED",
        sort_order="DESC",
    )
    images = [img for img in resp.data if img.lifecycle_state == "AVAILABLE"]
    return images[0].id if images else None


def find_subnet(network, compartment_id):
    resp = network.list_subnets(compartment_id=compartment_id)
    public = [s for s in resp.data if not s.prohibit_public_ip_on_vnic]
    chosen = public[0] if public else (resp.data[0] if resp.data else None)
    return chosen.id if chosen else None


def setup_network(network, compartment_id, ad):
    """Create a minimal public VCN (wizard-equivalent) if none is usable.

    Idempotent by display name: reuses 'a1-watch-vcn' and its subnet.
    The VCN default security list already allows inbound TCP 22.
    """
    import oci

    vcns = network.list_vcns(compartment_id=compartment_id, display_name="a1-watch-vcn").data
    if vcns:
        vcn = vcns[0]
    else:
        vcn = network.create_vcn(
            oci.core.models.CreateVcnDetails(
                compartment_id=compartment_id,
                cidr_block="10.0.0.0/16",
                display_name="a1-watch-vcn",
                dns_label="a1watch",
            )
        ).data
        network.create_internet_gateway(
            oci.core.models.CreateInternetGatewayDetails(
                compartment_id=compartment_id,
                vcn_id=vcn.id,
                display_name="a1-watch-igw",
                is_enabled=True,
            )
        )
        igw = network.list_internet_gateways(
            compartment_id=compartment_id, vcn_id=vcn.id
        ).data[0]
        network.update_route_table(
            vcn.default_route_table_id,
            oci.core.models.UpdateRouteTableDetails(
                route_rules=[
                    oci.core.models.RouteRule(
                        destination="0.0.0.0/0",
                        destination_type="CIDR_BLOCK",
                        network_entity_id=igw.id,
                    )
                ]
            ),
        )
        log("network_created")
    subnets = network.list_subnets(
        compartment_id=compartment_id, vcn_id=vcn.id, display_name="a1-watch-subnet"
    ).data
    if subnets:
        return subnets[0].id
    # Regional subnet (no AD pinned) so it works whichever AD has capacity.
    subnet = network.create_subnet(
        oci.core.models.CreateSubnetDetails(
            compartment_id=compartment_id,
            vcn_id=vcn.id,
            cidr_block="10.0.0.0/24",
            display_name="a1-watch-subnet",
            dns_label="a1watchsub",
        )
    ).data
    log("subnet_created")
    return subnet.id


def launch(compute, args, compartment_id, ad, subnet_id, image_id, ssh_key):
    import oci

    details = oci.core.models.LaunchInstanceDetails(
        compartment_id=compartment_id,
        availability_domain=ad,
        shape=SHAPE,
        shape_config=oci.core.models.LaunchInstanceShapeConfigDetails(
            ocpus=args.ocpus, memory_in_gbs=args.memory_gbs
        ),
        display_name=args.display_name,
        source_details=oci.core.models.InstanceSourceViaImageDetails(image_id=image_id),
        create_vnic_details=oci.core.models.CreateVnicDetails(
            subnet_id=subnet_id, assign_public_ip=True
        ),
        metadata={"ssh_authorized_keys": ssh_key},
    )
    resp = compute.launch_instance(details)
    return resp.data


def is_fatal(exc):
    status = getattr(exc, "status", None)
    return status in (400, 401, 403, 404)


def is_capacity_error(exc):
    text = f"{getattr(exc, 'code', '')} {getattr(exc, 'message', '')}".lower()
    return "capacity" in text


def run(args):
    config, identity, compute, network = build_clients(args.config_file, args.profile)
    tenancy_id = config["tenancy"]
    compartment_id = args.compartment_id or tenancy_id
    ads = list_ads(identity, tenancy_id)
    log("start", shape=SHAPE, ocpus=args.ocpus, memory_gbs=args.memory_gbs, ads=ads,
        launch=args.launch)

    subnet_id = image_id = ssh_key = None
    if args.launch:
        found = existing_instance(compute, compartment_id, args.display_name)
        if found is not None:
            log("already_exists", state=found.lifecycle_state)
            return 0
        used_ocpus, used_memory = a1_usage(compute, compartment_id)
        log("a1_usage", ocpus=used_ocpus, memory_gbs=used_memory)
        if not args.allow_over_free and (
            used_ocpus + args.ocpus > 2.0 or used_memory + args.memory_gbs > 12.0
        ):
            log("fatal", reason="always_free_allowance_would_be_exceeded",
                used_ocpus=used_ocpus, used_memory_gbs=used_memory)
            return 2
        subnet_id = args.subnet_id or find_subnet(network, compartment_id)
        if not subnet_id and args.setup_network:
            subnet_id = setup_network(network, compartment_id, ads[0])
        image_id = args.image_id or find_image(compute, compartment_id, args.os_name)
        if not subnet_id or not image_id:
            log("fatal", reason="subnet_or_image_not_found",
                subnet_found=bool(subnet_id), image_found=bool(image_id))
            return 2
        with open(args.ssh_public_key_file, encoding="utf-8") as fh:
            ssh_key = fh.read().strip()
        log("launch_ready", subnet_found=True, image_found=True)

    deadline = time.time() + args.max_minutes * 60
    delay = args.interval_seconds
    while True:
        for ad in ads:
            try:
                statuses = check_ad(compute, tenancy_id, ad, args.ocpus, args.memory_gbs)
            except Exception as exc:
                if getattr(exc, "status", None) == 429:
                    log("rate_limited", ad=ad)
                    time.sleep(min(delay * 3, 300))
                    continue
                if is_fatal(exc):
                    log("fatal", ad=ad, status=getattr(exc, "status", None),
                        code=getattr(exc, "code", None))
                    return 2
                log("check_error", ad=ad, error=type(exc).__name__)
                continue
            log("capacity", ad=ad, statuses=statuses)
            if any_available(statuses):
                if not args.launch:
                    notify(f"OCI {SHAPE} {args.ocpus} OCPU / {args.memory_gbs} GB "
                           f"available in {ad}")
                    return 0
                try:
                    inst = launch(compute, args, compartment_id, ad,
                                  subnet_id, image_id, ssh_key)
                except Exception as exc:
                    if is_capacity_error(exc):
                        log("launch_capacity_lost", ad=ad)
                        continue
                    if is_fatal(exc):
                        log("fatal", ad=ad, status=getattr(exc, "status", None),
                            code=getattr(exc, "code", None))
                        return 2
                    log("launch_error", ad=ad, error=type(exc).__name__)
                    continue
                log("launched", ad=ad, state=inst.lifecycle_state)
                notify(f"OCI {SHAPE} instance created: {inst.id} in {ad}")
                return 0
        if args.once or time.time() + delay > deadline:
            return 3
        time.sleep(delay)


def self_test():
    class Fake:
        def __init__(self, s):
            self.availability_status = s

    assert status_of(Fake("AVAILABLE")) == "AVAILABLE"
    assert status_of({"availability_status": "OUT_OF_HOST_CAPACITY"}) == "OUT_OF_HOST_CAPACITY"
    assert any_available(["OUT_OF_HOST_CAPACITY", "AVAILABLE"]) is True
    assert any_available(["OUT_OF_HOST_CAPACITY"]) is False
    assert any_available([]) is False
    print("self-test ok")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config-file", default=os.path.expanduser("~/.oci/config"))
    parser.add_argument("--profile", default="DEFAULT")
    parser.add_argument("--compartment-id", default=None,
                        help="defaults to the tenancy (root compartment)")
    parser.add_argument("--ocpus", type=float, default=DEFAULT_OCPUS)
    parser.add_argument("--memory-gbs", type=float, default=DEFAULT_MEMORY_GBS)
    parser.add_argument("--interval-seconds", type=int, default=60)
    parser.add_argument("--max-minutes", type=int, default=10)
    parser.add_argument("--once", action="store_true", help="check once, do not loop")
    parser.add_argument("--launch", action="store_true",
                        help="create the instance as soon as capacity appears")
    parser.add_argument("--allow-over-free", action="store_true",
                        help="allow exceeding the 2 OCPU / 12 GB Always Free A1 pool")
    parser.add_argument("--display-name", default=DEFAULT_DISPLAY_NAME)
    parser.add_argument("--subnet-id", default=None)
    parser.add_argument("--setup-network", action="store_true",
                        help="create a minimal public VCN/subnet if none exists")
    parser.add_argument("--image-id", default=None)
    parser.add_argument("--os-name", default="Canonical Ubuntu")
    parser.add_argument("--ssh-public-key-file", default=None)
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()

    if args.self_test:
        return self_test()
    if args.launch and not args.ssh_public_key_file:
        parser.error("--launch requires --ssh-public-key-file")
    try:
        return run(args)
    except Exception as exc:
        log("fatal", error=type(exc).__name__, status=getattr(exc, "status", None))
        return 2


if __name__ == "__main__":
    sys.exit(main())
