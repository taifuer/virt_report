"""Editorial signals for server virtualization. Signals rank evidence; they are not facts to publish."""
from __future__ import annotations

import re

POLICY = "server-engineering-v4"
ITEM_LIMIT = {"daily": 12, "weekly": 16, "monthly": 18}


def _patterns(rules: dict[str, str]) -> dict[str, re.Pattern]:
    return {key: re.compile(rule, re.I) for key, rule in rules.items()}


PATHS = _patterns({
    "CPU": r"\b(?:vcpus?|cpuid|vmx|n?svm|nvmx|vmcb|vmcs|kvm.run|vcpu_load|vm.exit|halt.polling|kvmclock|kvm/x86)\b|\bCPU (?:model|scheduling|overcommit)|虚拟处理器|处理器调度",
    "内存": r"\b(?:mmu|memslots?|gfn|ept|npt|guest.memfd|dirty (?:ring|pages?)|hugepages?|numa|balloon|virtio.mem|stage[- ]2|S2 (?:tracking|mapping|page tables?)|memory (?:management|tiering|overcommit)|page faults?|TLBs?)\b|内存|脏页",
    "磁盘": r"\b(?:virtio[-_/](?:blk|scsi)|vhost[-_/](?:blk|scsi)|nvme|qcow2|scsi|blkdebug|blockdev|block jobs?|iothreads?|FUA|IOPS|flush ordering|block[:/])|虚拟磁盘|块设备|存储卷",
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
_OPERATION_FAILURE = re.compile(
    r"\b(?:migration|hot[- ]?plug\w*|boot|resume)"
    r"(?:\s+(?:from|to|of|on|with|between|using)(?:\s+(?!and\b)[\w./:+-]+){1,9})?"
    r"\s+(?:(?:still|sometimes|consistently|always|can|may|might|would|does|did|not)\s+)*"
    r"(?:fails?|aborts?|hangs?)\b|\b(?:won't|cannot) boot\b", re.I)
_MISSED = re.compile(r"\b(?:miss(?:es|ed)?|loses?|drops?)\b.{0,65}\b(?:dirty (?:log|page)|write|interrupt|event|wake.?up)\b|\b(?:would|can|could|will) (?:be )?hung\b|\bnever (?:be )?(?:signalled|signaled|woken)\b", re.I)
_MAINT_OBJECT = re.compile(r"\b(?:docs?/|documentation|README|comments?|test (?:fixture|case|helper|suite|expectation)|unit tests?|build (?:system|script)|local variable name|log formatting|diagnostic output)\b", re.I)
_BOUNDARY = re.compile(r"\s*\[…\]\s*|(?<=[.!?;。；])\s+|\s+(?:but|whereas|however)\s+|\s+and\s+(?=(?:userspace|the (?:guest|host|device|driver|kernel)|KVM|QEMU)\s+)", re.I)
_NEGATED = re.compile(r"\b(?:no(?: longer)?|without|never|not|neither|cannot|can't|cannot reproduce|can't reproduce|could not reproduce|unable to reproduce|previously fixed|historical)\s+(?:(?:a|an|the|any|able to|evidence of|longer|observed?|reproduc\w*|cause[ds]?|trigger\w*|experience\w*)\s+)*$", re.I)
_RESOLVED = re.compile(r"\b(?:no longer reproducible|(?:cannot|can't|could not|unable to) reproduce|(?:is|was|has been) (?:already )?(?:fixed|resolved|ruled out))\b", re.I)
_FAIL_PRED = re.compile(r"\b(?:fail(?:s|ed|ure)?|abort(?:s|ed)?|hang(?:s|ing)?|hung|stall(?:s|ed)?|crash(?:es|ed)?|miss(?:es|ed)?|dropped?|los(?:e|es|t)|deadlock\w*|corrupt\w*|regression|reproducible)\b", re.I)
_REPRO = re.compile(r"\b(?:(?:can be|is|was|consistently|reliably) reproduced|(?:I|we) (?:can |could |have )?reproduc(?:e|ed)|(?:is |consistently )?reproducible)\b", re.I)
_TRIGGER = re.compile(r"\b(?:whenever|every time|always|consistently)\b|\bwhen\b(?!.*\b(?:could|might|may|would)\b)", re.I)
_HYPOTHESIS = re.compile(r"\b(?:if|unless|could|might|would|can|may|possible|potential|suppose|imagine)\b|\?", re.I)
_EXTRA_FAULT = re.compile(r"\b(?:regression(?! (?:test|coverage|check))|no longer reproducible)\b|\b(?:lose[sd]?|lost) (?:the |a )?(?:page|packet|write|interrupt)s?\b", re.I)
_DIRECT = {"observed", "reproducible", "triggered"}
# A named guest register/flag is a state-transfer object. Bind its loss to the
# migration/restore predicate; a bare register name or an example is not a defect.
_STATE_LOSS = re.compile(r"\b(?:migration|restore|resume)\b.{0,45}?\b(?:loses?|lost|drops?)\s+(?:the\s+)?(?:guest\s+)?(?:[A-Z][A-Z0-9_]+[\s`]+)?(?:register|device|interrupt|CPU)?\s*state\b", re.I)
_PROCESS_EXIT = re.compile(r"\b(?:aborts?|crashes?)\s+(?:the\s+)?(?:QEMU|VMM|hypervisor)(?:\s+process)?(?=\s*(?:[.:,;!?(]|$))|\b(?:QEMU|VMM|hypervisor)(?:\s+process)?\s+aborts?\b(?!\s+(?:the |a )?(?:operation|job|request|transfer|migration)\b)", re.I)


def fault_records(passage: str, origin: str, source: dict | None = None) -> list[dict]:
    """Bind modality to the fault predicate in an authored clause, before ranking."""
    records = []
    for clause in filter(None, (s.strip() for s in _BOUNDARY.split(passage))):
        hits = [m for rule in (_FAULT, _MISSED, _OPERATION_FAILURE, _EXTRA_FAULT, _STATE_LOSS, _PROCESS_EXIT)
                for m in rule.finditer(clause)]
        hits += [m for m in _DAMAGE.finditer(clause)
                 if _RESOURCE.search(clause, max(0, m.start()-55), m.end()+65)]
        hits = [m for m in hits if not re.match(r"hang(?:s|ing)? on to\b", clause[m.start():], re.I)]
        if not hits:
            continue
        affirmed = []
        for hit in hits:
            pred = _FAIL_PRED.search(clause, hit.start(), hit.end())
            if not (_NEGATED.search(clause[:hit.start()]) or
                    (pred and _NEGATED.search(clause[:pred.start()]))):
                affirmed.append(hit)
        imperative_fix = origin in {"title", ""} and re.search(
            r"(?:^|:\s*)do not\s+(?:spin|drop|lose|reuse|corrupt)\b", clause, re.I)
        if (not affirmed and not imperative_fix) or _RESOLVED.search(clause):
            status = "negated"
        elif re.search(r"\b(?:I|we) (?:have |already )?(?:fixed|addressed|resolved)\b", clause, re.I):
            status = "addressed"
        elif re.match(r"(?:if|unless|assuming|suppose)\b", clause, re.I) or clause.rstrip().endswith("?"):
            status = "possible"
        elif _REPRO.search(clause):
            status = "reproducible"
        elif _TRIGGER.search(clause) and not re.search(r"\b(?:could|might|would|may)\b|\?", clause, re.I):
            status = "triggered"
        elif _HYPOTHESIS.search(clause) or re.search(r"\b(?:to (?:minimi[sz]e|reduce|limit)|risk of)\b", clause, re.I):
            status = "possible"
        elif (_OBSERVED.search(clause) or _FAIL_PRED.search(clause) or _FAULT.search(clause)
              or _MISSED.search(clause) or imperative_fix):
            status = "observed"
        else:
            status = "possible"
        # A reviewer may quote an earlier failure and the author can report its
        # resolution. Carry both statements; do not manufacture an open issue.
        evidence = {k: v for k, v in (source or {}).items() if k in {"at", "url", "issue", "response"}}
        if evidence.get("response"):
            status = "addressed"
        records.append(dict(evidence, origin=origin, statement=clause, status=status,
                            consequence=bool(_OBSERVED.search(clause) or _OPERATION_FAILURE.search(clause) or _STATE_LOSS.search(clause) or _PROCESS_EXIT.search(clause)
                                             or status in {"triggered", "reproducible"})))
    return records


def change_evidence(title: str, passages: list[str]) -> tuple[bool, list[str]]:
    """Separate what is changed from supporting work and locate affirmed failure predicates."""
    actions = re.split(r"\s*(?:[,;]|\band\b|\bto\b)\s+(?=(?:add|update|fix|include|extend|document|prevent)\b)", title, flags=re.I)
    principal = actions[0]
    # A mailing-list or protocol name is an identifier, not the object being edited.
    action = re.sub(r"\bvirtio-comment\b", "virtio", principal, flags=re.I)
    supporting_only = bool(_MAINT_OBJECT.search(action) or _ROUTINE.search(principal) or
                           re.search(r"(?:^|:\s*|\]\s*)(?:document|describe|explain|add (?:a |an )?(?:regression |unit )?tests?)\b", principal, re.I))
    damage = _FAULT.search(principal)
    ancillary = _MAINT_OBJECT.search(action)
    if (damage and ancillary and damage.start() < ancillary.start() and
            re.search(r"\b(?:fix|prevent|avoid|repair|eliminate)\s+(?:a |the )?$", principal[:damage.start()], re.I)):
        supporting_only = False
    # Coordinated predicates can have different subjects and polarity, e.g.
    # "the CPU records no PML entry and userspace can miss the page".
    faults = [r["statement"] for p in passages for r in fault_records(p, "") if r["status"] != "negated"]
    maintenance = supporting_only or (_MAINTENANCE.search(principal) or _HOUSEKEEPING.search(principal)) and not faults
    return bool(maintenance), faults


def original_prose(value: str, limit: int = 900) -> str:
    """Ignore quoted history, diffs, mail automation and signatures when inferring impact."""
    lines = []
    for line in (value or "")[:3 * limit].splitlines():
        line = line.strip()
        if re.match(r"^(?:(?:changes (?:in|from|since) (?:v|rc)\d+|in v\d+|version history)\s*:|[- ]*(?:begin )?forwarded message\b)", line, re.I):
            break
        # Git shortlogs enumerate other commits; they are not assertions made
        # about this submission, even when there is no mail signature separator.
        if (re.match(r"^[0-9a-f]{7,40}:\s+\S", line)
                or re.fullmatch(r"[A-Z][\w.’'-]+(?: [A-Z][\w.’'-]+){1,4} \(\d+\):", line)):
            break
        if line in {"---", "--"} or line.startswith(("diff --git ", "@@ ", "-----Original Message-----",
                                                     "-----BEGIN PGP SIGNATURE", "________________________________")):
            break
        if line and not line.startswith((">", "+", "-")) and not re.match(
                r"(?:[\w-]+-by:|Cc:|Fixes:|On .+ wrote:|https?://)", line, re.I):
            lines.append(line)
    return " ".join(lines)[:limit]


def assess(title: str, opening: str = "", update: str = "", *, reviews: tuple[str, ...] = (),
           context: dict | None = None) -> dict:
    """Separate path, operation and consequence. Architecture and popularity cannot establish value."""
    title = " ".join((title or "").split())
    context = context or {}
    root = context.get("opening") or {"excerpt": opening}
    latest = context.get("latest") or {"excerpt": update}
    discussion = context.get("reviews", [{"excerpt": r} for r in reviews])
    lanes = [("title", {"at": root.get("at"), "url": root.get("url"), "excerpt": title}), ("opening", root),
             *(("review", r) for r in discussion)]
    known = {r.get("url") for r in discussion} | {(r.get("response") or {}).get("url") for r in discussion}
    if not latest.get("url") or latest["url"] not in known:
        lanes.append(("update", latest))
    passages = [original_prose(c.get("excerpt", ""), 1800) for _, c in lanes]
    records = [r for (origin, c), p in zip(lanes, passages)
               for r in fault_records(c.get("fault_statement") or p, origin, c)]
    # A repeated observation in the cover and a review is one assertion. An
    # explicit author response supersedes that assertion, not unrelated faults.
    def assertion(s: str) -> str:
        s = re.sub(r"^(?:I|we) (?:observed|reproduced|confirmed|found) (?:that )?", "", s, flags=re.I)
        return " ".join(re.findall(r"[\w]+", s.casefold()))
    responses = {assertion(r["statement"]):r["response"] for r in records if r.get("response")}
    for r in records:
        if r["status"] in _DIRECT and (reply := responses.get(assertion(r["statement"]))):
            r.update(status="addressed",response=reply)
    text = " ".join(passages)
    paths = [key for key, pattern in PATHS.items() if pattern.search(text)]
    operations = [key for key, pattern in OPERATIONS.items() if pattern.search(text)
                  and not (key == "迁移" and _SOURCE_MIGRATION.search(title))]
    accounting = any(_RESOURCE_CHARGE.search(p) for p in passages)
    if accounting:
        operations.append("资源核算")
    maintenance, _ = change_evidence(title, [title])
    blocker = bool(_COMMON_BLOCKER.search(title + " " + original_prose(opening, 350)))
    if not blocker and (maintenance or _SOURCE_MIGRATION.search(title) or _PERIPHERAL.search(title)):
        return {"tier": 0, "paths": [], "operations": [], "impact": "", "performance": False,
                "kind": "maintenance", "reason": "板级模拟或例行维护"}
    # Require the predicate and its object in the same authored passage. A title
    # can identify the subsystem; an unrelated sentence cannot supply the damage.
    server = bool(paths or ((operations or (records and re.search(r"\b(?:host|guest|x86|arm64)\b", text, re.I))) and _HOST.search(text)) or
                  re.search(r"\b(?:live migration|migration:|host kernel|host (?:crash|panic)|QEMU process)\b|热迁移", text, re.I))
    clauses = [c for p in passages for c in re.split(r"(?<=[.!?。；;])\s+", p) if c]
    risk = any(r["status"] != "negated" for r in records) or any(
        _HANDOFF.search(c) and not re.search(r"\b(?:no|without|never|not)\b", c, re.I) for c in clauses)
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
    order = {"reproducible": 0, "triggered": 0, "observed": 1, "addressed": 2, "possible": 3, "negated": 4}
    record = min(records, key=lambda r: (order[r["status"]], not r["consequence"]), default={})
    status = record.get("status")
    measurements = [c for c in clauses if _METRIC.search(c) and _EFFECT.search(c) and _MEASURED.search(c)
                    and not _HYPOTHESIS.search(c)]
    measured_effect = measure and bool(measurements)
    comparison = next((c for c in measurements if re.search(
        r"\b\d[\d.,]*(?:[kKmM]|\s*(?:ns|us|ms|IOPS|GB/s|%))?\s*(?:[\w/%]+\s+)?(?:to|versus|vs\.?)\s+\d", c, re.I)), "")
    # In a long-period pool hundreds of one-off reports can describe a fault.
    # Preserve separately what the author says the current submission implements.
    # A reviewer's wish, cited shortlog or future design cannot supply this receipt.
    implementation = next((s for s in _BOUNDARY.split(passages[1])
        if re.search(r"(?:^|[,!]\s+)(?:this|the) (?:series|patch(?: series| set)?|change) "
                     r"(?:implements|adds|introduces|enables)\b", s, re.I)
        and _CAPABILITY.search(s) and not _HYPOTHESIS.search(s)
        and not re.search(r"\b(?:proposal|prototype plan|possible|future)\b", s, re.I)), "")
    direct = tier == 3 and (status in _DIRECT or measured_effect)
    return {"tier": tier, "kind": kind, "direct_effect": direct, "failure_record": record,
            "failure_evidence": record.get("statement", "") if status != "negated" else "",
            "failure_scope": ("stated" if status in _DIRECT else "conditional" if status == "possible" else status or ""),
            "paths": paths, "operations": operations, "impact": impact,
            "performance": server and measure, "measured_effect": measured_effect, "measured_comparison": comparison,
            "implementation_evidence": {"statement": implementation, "url": root.get("url")} if implementation else {},
            "reason": impact or "待按原始材料判断"}


def priority_review(cards: list[dict], period: str) -> list[str]:
    """Give a few independent, explicitly evidenced runtime failures a disposition.

    This spends no extra candidate or publication slots. A writer can prefer
    another item, but must identify it and account for the trade-off.
    """
    if period not in ITEM_LIMIT or len(cards) <= ITEM_LIMIT[period]:
        return []
    covered, result = set(), []
    def period_risk(card: dict) -> int:
        # A cover letter or issue reporting corruption is different from a
        # speculative review objection, or a mention in a stable changelog.
        a = card.get("engineering") or {}
        fact = a.get("failure_record") or {}
        if fact.get("origin") != "title":
            return 0
        statement = fact.get("statement", "")
        if (_STATE_LOSS.search(statement) or
                re.search(r"\b(?:data (?:loss|corruption)|flush ordering)\b|数据(?:丢失|损坏)",
                          statement, re.I)):
            return 2
        return int(bool({"启动", "迁移", "恢复与可用性"}.intersection(a.get("operations", ()))))

    ordered = cards if period == "daily" else sorted(cards, key=period_risk, reverse=True)
    for card in ordered:
        a = card.get("engineering") or {}
        record = a.get("failure_record") or {}
        # A proposed input validation guard is not a reported runtime
        # regression. Do keep actual failures in feature reviews.
        if (card.get("category") == "feature" and record.get("origin") == "opening"
                and re.fullmatch(r"\w+ aborts? on (?:any )?validation failure[.!]?",
                                 record.get("statement", ""), re.I)):
            continue
        if (record.get("origin") not in {"title", "opening", "review", "update"}
                or record.get("status") not in _DIRECT or not a.get("direct_effect")
                or a.get("kind") not in {"compatibility", "correctness"}):
            continue
        if period != "daily" and not period_risk(card):
            continue
        key = card.get("url") or (card.get("subject"), record["statement"])
        if key in covered:
            continue
        covered.add(key)
        result.append(card["ref"])
        if len(result) == ITEM_LIMIT[period] // 3:
            break
    return result


def performance_topic(assessment: dict) -> bool:
    return bool(assessment["tier"] and (assessment["performance"]
                or "超分与调度" in assessment["operations"]))


def evidenced_operations(body: str) -> set[str]:
    """Topic admission from prose requires an operation, affected object and action together."""
    result = set()
    for sentence in _BOUNDARY.split(original_prose(body, 2400)):
        facts = fault_records(sentence, "opening")
        observed = any(r["status"] in _DIRECT for r in facts)
        if (not _OBJECT.search(sentence) or _SOURCE_MIGRATION.search(sentence)
                or _UNIMPLEMENTED.search(sentence) or (_HYPOTHESIS.search(sentence) and not observed)):
            continue
        if not (_CHANGE.search(sentence) or _EFFECT.search(sentence)
                or observed):
            continue
        result.update(k for k, pattern in OPERATIONS.items() if pattern.search(sentence))
    return result
