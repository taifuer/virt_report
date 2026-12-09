"""Editorial signals for server virtualization. Signals rank evidence; they are not facts to publish."""
from __future__ import annotations

import re

POLICY = "server-engineering-v2"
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
_MAINTENANCE = re.compile(
    r"\b(?:docs?/|documentation|README(?:\.rst)?|(?<!virtio-)comments?\b|test (?:fixture|case|helper|suite|expectation)|"
    r"unit tests?|build (?:system|script)|meson\.build|rename\b|refactor(?:ing)?\b|(?:local )?variable name|"
    r"add (?:a |an )?(?:regression |unit |q)?tests?\b|tests?/|selftests?\b|checkpatch|CI (?:job|script))", re.I)
_FAULT = re.compile(
    r"\b(?:data loss|(?:data|guest memory|file system|image|state) corruption|corrupt(?:s|ed|ing)? (?:the |guest |disk |host )?"
    r"(?:data|memory|image|state|file|pages?)|deadlock\w*|lock (?:order )?inversion|livelock|use.after.free|double.free|"
    r"UAF|crash(?:es|ed)?|kernel panic|hangs?|stall(?:s|ed)?|spin(?:s|ning)? on|fails? to (?:boot|migrate|resume)|"
    r"(?:cannot|can't) (?:boot|migrate|resume|restore)|flush ordering|isolation (?:failure|violation))\b"
    r"|数据损坏|死锁|卡死|崩溃|隔离失效", re.I)
_DAMAGE = re.compile(r"\b(?:stale|duplicate|lost|los(?:e|es|ing)|leak\w*|rollback|assert(?:ion)?|reuse|incompatib\w*)\b", re.I)
_RESOURCE = re.compile(r"\b(?:ExtINT|IRQs?|interrupts?|entries|buffers?|packets?|writes?|IOVA|mappings?|memslots?|"
                       r"migration file|file descriptors?|guest pages?|queue descriptors?|net_socket_send|S2 tracking)\b", re.I)
_OBSERVED = re.compile(
    r"\b(?:data loss|data corruption|deadlock\w*|lock inversion|(?:TX|RX|queue) stall|spin(?:s|ning)? on (?:TX|RX|I/O) errors?|"
    r"(?:host|guest|QEMU|kernel) (?:crash\w*|panic\w*|hang\w*)|cannot (?:resume|boot|migrate)|fails? to boot|"
    r"(?:los(?:t|e|es)|dropped) (?:dirty ring entr\w*|ExtINT|packets?|writes?|interrupts?)|flush ordering|"
    r"(?:use.after.free|double.free|UAF))\b", re.I)
_CONTRACT = re.compile(r"\b(?:backward[- ]compatib\w*|ABI (?:break|mismatch)|(?:older|previous) (?:versions?|guests?|hosts?|destination)|"
                       r"incompatib\w* (?:state|stream|format|CPU model)|migration compatib\w*|old migration stream)\b", re.I)
_UNIMPLEMENTED = re.compile(r"\b(?:discuss|consider|explore|possible support|ideas? for|wish ?list|brainstorm)\b", re.I)
_OBJECT = re.compile(r"\b(?:queues?|vrings?|descriptors?|state|routing|interrupts?|mappings?|registers?|pages?|"
                     r"backend|protocol|hotplug|slots?|memory isolation|device assignment|CPU model|firmware)\b", re.I)
_EFFECT = re.compile(r"\b(?:improv\w*|reduc\w*|restore\w*|eliminat\w*|speed\w*|lower\w*|sav\w*|parallel\w*|avoid\w*|offload\w*)\b|降低|缩短|提升|减少", re.I)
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
        if line in {"---", "--"} or line.startswith(("diff --git ", "@@ ", "-----Original Message-----",
                                                     "-----BEGIN PGP SIGNATURE", "________________________________")):
            break
        if line and not line.startswith((">", "+", "-")) and not re.match(
                r"(?:[\w-]+-by:|Cc:|Fixes:|On .+ wrote:|https?://)", line, re.I):
            lines.append(line)
    return " ".join(lines)[:limit]


def assess(title: str, opening: str = "", update: str = "", *, reviews: tuple[str, ...] = ()) -> dict:
    """Separate path, operation and consequence. Architecture and popularity cannot establish value."""
    title = " ".join((title or "").split())
    passages = [title, *(original_prose(x) for x in (opening, *reviews, update) if x)]
    text = " ".join(passages)
    paths = [key for key, pattern in PATHS.items() if pattern.search(text)]
    operations = [key for key, pattern in OPERATIONS.items() if pattern.search(text)
                  and not (key == "迁移" and _SOURCE_MIGRATION.search(title))]
    accounting = any(_RESOURCE_CHARGE.search(p) for p in passages)
    if accounting:
        operations.append("资源核算")
    primary = re.split(r"[,;]\s*(?:and\s+)?(?:add|update|include|extend) (?:an? )?(?:regression |unit )?"
                       r"(?:tests?|documentation|comments?)\b", title, maxsplit=1, flags=re.I)[0]
    maintenance = bool(_ROUTINE.search(primary) or _MAINTENANCE.search(primary) or _HOUSEKEEPING.search(primary)
                       or re.search(r"(?:^|:\s+|\]\s+)(?:document|describe|explain)\b", primary, re.I))
    blocker = bool(_COMMON_BLOCKER.search(title + " " + original_prose(opening, 350)))
    if not blocker and (maintenance or _SOURCE_MIGRATION.search(title) or _PERIPHERAL.search(title)):
        return {"tier": 0, "paths": [], "operations": [], "impact": "", "performance": False,
                "kind": "maintenance", "reason": "板级模拟或例行维护"}
    # Require the predicate and its object in the same authored passage. A title
    # can identify the subsystem; an unrelated sentence cannot supply the damage.
    server = bool(paths or (operations and _HOST.search(text)) or
                  re.search(r"\b(?:live migration|migration:|host kernel|host (?:crash|panic)|QEMU process)\b|热迁移", text, re.I))
    clauses = [c for p in passages for c in re.split(r"(?<=[.!?。；;])\s+", p) if c]
    risk = any((_FAULT.search(c) or (_DAMAGE.search(c) and _RESOURCE.search(c)) or
                _HANDOFF.search(c) or _OPERATION_FAILURE.search(c)) for c in clauses)
    measure = any(_METRIC.search(c) and (_EFFECT.search(c) or _MEASURED.search(c)) for c in clauses)
    contract = any(_CONTRACT.search(c) for c in clauses)
    capability = any((_CAPABILITY.search(c) or ("GPU" in paths and re.search(r"\blive migration\b", c, re.I)))
                     and _CHANGE.search(c) for c in clauses)
    # Mere discussion of a possible feature gets no bonus until evidence names a change.
    concrete = any(not _UNIMPLEMENTED.search(c) and _CHANGE.search(c)
                   and (_OBJECT.search(c) or _CAPABILITY.search(c) or _HANDOFF.search(c)
                        or ("GPU" in paths and re.search(r"\blive migration\b", c, re.I))) for c in clauses)
    if blocker or (server and risk):
        tier, kind, impact = (3, "compatibility", "迁移与接口兼容性") if contract else (3, "correctness", "正确性与可靠性")
    elif server and (measure or accounting):
        tier, kind, impact = 3, "efficiency", "性能与资源效率"
    elif server and contract:
        tier, kind, impact = 2, "compatibility", "迁移与接口兼容性"
    elif server and ((capability and concrete) or _CPU_ABI.search(title)):
        tier, kind, impact = 3, "capability", "虚机接口与运行能力"
    elif server and concrete:
        tier, kind, impact = 2, "capability", "运行路径与设备能力"
    else:
        tier, kind, impact = 1, "unknown", ""
    # Explicit runtime effects in a title/technical objection are stronger than
    # architecture or an incidental keyword elsewhere in a long design history.
    direct = tier == 3 and (any(_OBSERVED.search(p) for p in (title, *reviews))
                            or (measure and any(_METRIC.search(c) and _MEASURED.search(c) for c in clauses)))
    return {"tier": tier, "kind": kind, "direct_effect": direct, "paths": paths, "operations": operations, "impact": impact,
            "performance": server and measure,
            "reason": impact or "待按原始材料判断"}


def performance_topic(assessment: dict) -> bool:
    return bool(assessment["tier"] and (assessment["performance"]
                or "超分与调度" in assessment["operations"]))
