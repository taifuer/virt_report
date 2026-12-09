"""Editorial signals for server virtualization. Signals rank evidence; they are not facts to publish."""
from __future__ import annotations

import re

POLICY = "server-engineering-v1"
ITEM_LIMIT = {"daily": 12, "weekly": 16, "monthly": 18}


def _patterns(rules: dict[str, str]) -> dict[str, re.Pattern]:
    return {key: re.compile(rule, re.I) for key, rule in rules.items()}


PATHS = _patterns({
    "CPU": r"\b(?:vcpus?|cpuid|vmx|n?svm|nvmx|vmcb|vmcs|kvm.run|vcpu_load|vm.exit|halt.polling|kvmclock|kvm/x86)\b|\bCPU (?:model|scheduling|overcommit)|虚拟处理器|处理器调度",
    "内存": r"\b(?:mmu|memslots?|gfn|ept|npt|guest.memfd|dirty (?:ring|pages?)|hugepages?|numa|balloon|virtio.mem|stage[- ]2|S2 (?:tracking|mapping|page tables?)|memory (?:management|tiering|overcommit)|page faults?|TLBs?)\b|内存|脏页",
    "磁盘": r"\b(?:virtio[-_/](?:blk|scsi)|vhost[-_/](?:blk|scsi)|nvme|qcow2|scsi|blkdebug|blockdev|iothreads?|FUA|IOPS|flush ordering|block[:/])|虚拟磁盘|块设备|存储卷",
    "网络": r"\b(?:virtio[-_/]net|vhost[-_/]net|vhost-user-net|vdpa|rdma|tap|passt|vmxnet3|net_socket|net/socket|net:|virtqueue pairs?)|虚拟网卡|网络卸载|收发队列",
    "GPU": r"\b(?:vgpu|virtio[-_/]gpu|vhost-user-gpu|mxgpu|mig-backed)\b|\bNVIDIA\b.{0,24}\b(?:VFIO|FSP)\b|GPU.{0,8}(?:直通|虚拟化|热迁移)",
    "直通与设备": r"\b(?:vfio|virtio|vhost|virtqueues?|iommufd|iommu|smmuv?[23]?|sr-iov|pci passthrough|dma-buf|iova)\b|设备直通|设备分配",
    "中断": r"\b(?:irqfd|IRQs?|interrupts?|x2?apic|lapic|apic|extint|avic|v?gic(?:v?[- ]?[2-5])?|MSI(?:-X)?|posted interrupt|imsic)\b|中断",
})
OPERATIONS = _patterns({
    "启动": r"\b(?:boot|startup|launch|vcpu creation|VM creation)\b|虚机启动|虚拟机启动",
    "迁移": r"\b(?:migrat(?:e|es|ed|ing|ion)|multifd|pre-?copy|post-?copy|switchover|stop.copy)\b|热迁移|停机窗口",
    "热升级": r"\b(?:live[- ](?:update|upgrade)|livepatch|kexec handover)\b|热升级|内核热更新",
    "热插拔": r"\bhot[- ]?(?:un)?plug\w*|热插拔",
    "恢复与可用性": r"\b(?:failover|restore|recovery|checkpoint|resume|redeploy)\w*|故障切换|重新部署|故障恢复",
    "超分与调度": r"overcommit|oversubscription|halt.polling|steal time|vcpu schedul|cpu pinning|资源超分|内存超分|虚机密度",
})
_HOST = re.compile(r"\b(?:KVM|QEMU|libvirt|kubevirt|hypervisors?|guests?|VMs?|virtual machines?|SEV|TDX|CCA Realm|IOThread)\b|虚拟机|虚机|云服务器", re.I)
_PERIPHERAL = re.compile(r"\b(?:stm32\w*|quadspi|m25p80|rock\s*5[ab]|rk3588|xlnx-zcu\d+|aspeed|bmc|microcontroller|avr32|pmbus|ctucan|decodetree)\b|\b(?:board|SoC)[ -](?:emulation|model|support)|开发板|单片机", re.I)
_ROUTINE = re.compile(r"\b(?:fix(?:es)? (?:a )?typos?|spelling|whitespace|checkpatch|code formatting|style cleanup|MAINTAINERS|qapi/meson|meeting agenda|conference call|image updates)\b|^\s*(?:\[[^\]]+\]\s*)*(?:tests?/tcg|docs/)|拼写|格式整理", re.I)
_SOURCE_MIGRATION = re.compile(r"migrat\w* (?:to (?:meson|git|python)|build |(?:the )?CI)|decodetree migration|迁移构建", re.I)
_SEVERE = re.compile(r"\b(?:corrupt\w*|data loss|deadlock\w*|regression|crash\w*|hangs?|stall(?:s|ed)?|spin(?:s|ning)? on|use.after.free|double.free|stale|lost|los(?:e|ing)|leak\w*|rollback|assert(?:ion)?|incompatib\w*|fails? to (?:boot|migrate)|cannot (?:boot|migrate)|flush ordering|isolation (?:failure|violation))\b|\bCVE-\d{4}-\d+|数据损坏|丢失|死锁|卡死|崩溃|隔离失效", re.I)
_METRIC = re.compile(r"\b(?:p(?:95|99|999)|latenc\w*|throughput|iops|downtime|zero.copy|cpu (?:time|usage|cost|overhead)|memory footprint|overcommit\w*|overhead|contention|vm density|batch(?:ing)?|parallel (?:state|queue)|offload\w*)\b|时延|延迟|吞吐|停机时间|密度|卸载|资源超分", re.I)
_CHANGE = re.compile(r"\b(?:fix\w*|support\w*|enable\w*|add\w*|prevent\w*|wait\w*|preserv\w*|reject\w*|validat\w*|parallel\w*|reset\w*|handshake|restore|compatib\w*|remove\w*|introduc\w*|clear\w*|drop\w*|avoid\w*|reduc\w*|recover\w*)\b|修复|支持|引入|调整|交接|保留|新增|切换", re.I)
_MEASURED = re.compile(r"\b(?:from\s+\d|by\s+\d|\d+(?:\.\d+)?\s*(?:ns|us|ms|iops|gbps)\b)|\d(?:\.\d+)?\s*%|实测|基线", re.I)
_HOUSEKEEPING = re.compile(r"(?:\[syzbot\]\s*(?:Monthly|Weekly)|\biotests?:.{0,30}spurious|\binclude linux/[\w./]+\.h|^.*\btests/functional: use QMP to query)", re.I)
_COMMON_BLOCKER = re.compile(r"(?:x86|arm64|server|release|production|migration|live update).{0,45}(?:build failure|fails? to build|build regression|release blocker)|(?:breaks?|blocks?) (?:the )?(?:kernel|QEMU|release|production) build", re.I)
_HANDOFF = re.compile(r"\b(?:clear|invalidate|flush|unmap)\w*\b.{0,65}\b(?:asid|vmcb|iova|tlb|mapping)\b.{0,65}\b(?:migration|teardown|vcpu free|device detach)\b", re.I)
_CAPABILITY = re.compile(r"\b(?:ioctls?|ABI|(?:KVM|VFIO|libvirt|virtio) API|guest.memfd|dirty (?:logging|tracking)|pre.fault|precopy|postcopy|live[- ]update|atomic switchover|device state transfer|multiqueue|vGPU (?:manager|migration interface))\b|\bKVM_[A-Z0-9]+_[A-Z0-9_]+\b", re.I)
_CPU_ABI = re.compile(r"\b(?:named|versioned|baseline) CPU models?\b", re.I)
_RESOURCE_CHARGE = re.compile(r"\b(?:charg(?:e|es|ing)|account(?:ing)?)\b.{0,90}\b(?:memcg|cgroups?|memory budget|tenant quota)\b|租户资源核算|虚机内存记账", re.I)
_OPERATION_FAILURE = re.compile(r"\b(?:migration|hot[- ]?plug\w*|boot|resume)\b.{0,90}\b(?:fails?|aborts?|hangs?)\b|\b(?:won't|cannot) boot\b", re.I)


def original_prose(value: str, limit: int = 900) -> str:
    """Ignore quoted history, diffs, mail automation and signatures when inferring impact."""
    lines = []
    for line in (value or "")[:3 * limit].splitlines():
        line = line.strip()
        if line in {"---", "--"} or line.startswith(("diff --git ", "@@ ")):
            break
        if line and not line.startswith((">", "+", "-")) and not re.match(
                r"(?:[\w-]+-by:|Cc:|Fixes:|On .+ wrote:|https?://)", line, re.I):
            lines.append(line)
    return " ".join(lines)[:limit]


def assess(title: str, opening: str = "", update: str = "") -> dict:
    """Separate path, operation and consequence. Architecture and popularity cannot establish value."""
    title = " ".join((title or "").split())
    text = " ".join((title, original_prose(opening), original_prose(update)))
    paths = [key for key, pattern in PATHS.items() if pattern.search(text)]
    operations = [key for key, pattern in OPERATIONS.items() if pattern.search(text)
                  and not (key == "迁移" and _SOURCE_MIGRATION.search(title))]
    accounting = bool(_RESOURCE_CHARGE.search(title))
    if accounting:
        operations.append("资源核算")
    peripheral = bool(_PERIPHERAL.search(title) or _ROUTINE.search(title) or _SOURCE_MIGRATION.search(title)
                      or _HOUSEKEEPING.search(title))
    # A board model mentioned as a reproducer for a shared backend is not a board-only change.
    shared = any(pattern.search(title) for pattern in PATHS.values())
    blocker = bool(_COMMON_BLOCKER.search(title + " " + original_prose(opening, 350)))
    if peripheral and not (blocker or (shared and _SEVERE.search(title))):
        return {"tier": 0, "paths": [], "operations": [], "impact": "", "performance": False,
                "reason": "板级模拟或例行维护"}
    server = bool(paths or _HOST.search(text) or ("迁移" in operations and
                  re.search(r"\bmigration:|multifd|热迁移|live migration", text, re.I)))
    risk = bool(_SEVERE.search(text) or _HANDOFF.search(title) or _OPERATION_FAILURE.search(title) or blocker
                or re.search(r"\b(?:livelock|UAF|data corruption)\b", text, re.I))
    measure = bool(_METRIC.search(text) and (_CHANGE.search(text) or _MEASURED.search(text)
                   or re.search(r"\bimprov\w*\b|优化", text, re.I)))
    if server and risk:
        tier, impact = 3, "正确性与可靠性"
    elif server and (measure or accounting):
        tier, impact = 3, "性能与资源效率"
    elif ((paths or (operations and _HOST.search(title))) and _CAPABILITY.search(title) and _CHANGE.search(title)
          or ("CPU" in paths and _CPU_ABI.search(title))):
        tier, impact = 3, "虚机接口与运行能力"
    elif server and (operations or _CHANGE.search(text)):
        tier, impact = 2, "运行能力与兼容性"
    else:
        tier, impact = 1, ""
    return {"tier": tier, "paths": paths, "operations": operations, "impact": impact,
            "performance": server and measure,
            "reason": impact or "待按原始材料判断"}


def performance_topic(assessment: dict) -> bool:
    return bool(assessment["tier"] and (assessment["performance"]
                or "超分与调度" in assessment["operations"]))
