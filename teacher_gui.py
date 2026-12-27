#!/usr/bin/env python3
"""极域V6.0教师端 - 逐字节匹配真实抓包，带调试日志。

运行后会弹出两个窗口：
- 主窗口：显示命令提示符 teacher>，用于输入操作命令。
- 日志窗口：PowerShell 实时 tail teacher_sim.log。
"""
import socket, struct, threading, time, random, sys, os, uuid, colorsys, ipaddress
import logging, logging.handlers
from PIL import Image, ImageOps
import io
import subprocess
import hashlib, json, ssl, urllib.request, urllib.error

APP_DIR = os.path.dirname(os.path.abspath(__file__))
LOG_DIR = os.path.join(APP_DIR, 'logs')
try:
    os.makedirs(LOG_DIR, exist_ok=True)
    _log_probe = os.path.join(LOG_DIR, '.write_test')
    with open(_log_probe, 'w', encoding='utf-8') as _f:
        _f.write('ok')
    os.remove(_log_probe)
except OSError:
    LOG_DIR = os.path.join(os.path.expanduser('~'), 'teacher_gui_logs')
    os.makedirs(LOG_DIR, exist_ok=True)
LOG_PATH = os.path.join(LOG_DIR, 'teacher_sim.log')

# 默认文件日志级别：INFO 已足够，DEBUG 太占空间。
# 运行中可用 debug on/off 切换。
FILE_LOG_LEVEL = logging.INFO


def get_file_handler():
    """返回当前的文件日志 handler（不存在返回 None）。"""
    for h in logging.getLogger().handlers:
        if isinstance(h, logging.handlers.RotatingFileHandler):
            return h
    return None


def set_file_log_level(level):
    """切换文件日志级别并持久化到全局变量。"""
    global FILE_LOG_LEVEL
    FILE_LOG_LEVEL = level
    fh = get_file_handler()
    if fh:
        fh.setLevel(level)


def clear_old_logs():
    """启动时清理上一次的日志文件，避免累积过大。"""
    for path in [LOG_PATH] + [f'{LOG_PATH}.{i}' for i in range(1, 4)]:
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError as e:
            # 如果删不掉（比如被其他进程占用），至少不要阻止程序启动
            print(f'[警告] 删除旧日志 {path} 失败：{e}', file=sys.stderr)


def setup_logging():
    logger = logging.getLogger()
    logger.setLevel(logging.DEBUG)  # 允许 DEBUG 通过，由 handler 决定是否写入
    if logger.handlers:
        logger.handlers.clear()

    clear_old_logs()

    fh = logging.handlers.RotatingFileHandler(
        LOG_PATH, maxBytes=10*1024*1024, backupCount=3, encoding='utf-8'
    )
    fh.setLevel(FILE_LOG_LEVEL)
    fmt = logging.Formatter(
        '%(asctime)s.%(msecs)03d [%(levelname)-8s] [%(threadName)-12s] %(filename)s:%(lineno)d - %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S'
    )
    fh.setFormatter(fmt)
    logger.addHandler(fh)

    # 日志由独立窗口实时显示，主窗口只保留命令交互，所以不再输出到 stdout。
    # 如需在控制台也看日志，可取消下面注释。
    # ch = logging.StreamHandler(sys.stdout)
    # ch.setLevel(logging.INFO)
    # ch.setFormatter(logging.Formatter('%(asctime)s [%(levelname)s] %(message)s'))
    # logger.addHandler(ch)

    logger.info('日志系统初始化完成，级别=%s，log 文件：%s',
                logging.getLevelName(FILE_LOG_LEVEL), LOG_PATH)
    return logger


def spawn_log_window():
    """在独立的命令行窗口中实时跟踪日志文件。"""
    # 确保日志文件已存在，避免 PowerShell Get-Content 报错。
    if not os.path.exists(LOG_PATH):
        open(LOG_PATH, 'a', encoding='utf-8').close()

    # 强制 PowerShell 控制台使用 UTF-8，避免中文日志乱码。
    ps_cmd = (
        f'chcp 65001 | Out-Null; '
        f'[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; '
        f'Get-Content -Path "{LOG_PATH}" -Wait -Tail 50 -Encoding UTF8'
    )
    try:
        subprocess.Popen(
            ['start', 'powershell', '-NoExit', '-Command', ps_cmd],
            shell=True,
            creationflags=subprocess.CREATE_NEW_CONSOLE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL
        )
        print('[启动] 已打开实时日志窗口（PowerShell 跟踪 log，UTF-8）')
    except Exception as e:
        print(f'[启动] 打开日志窗口失败：{e}')


logger = setup_logging()

MCAST, PORT = '224.50.50.42', 4705
SESSION_MCAST_PREFIX = '225.2'
SESSION_BASE_PORT = 5000
SESSION_PORT_STRIDE = 0x200
TGUID = uuid.UUID('{F96A6D19-5B29-46B9-AB95-8A143ECDDC26}')

oonc_seq = 0
cmd_seq = 0

MAGIC_NAMES = {
    0x434E4F4F: 'OONC',
    0x434E414E: 'NANC',
    0x434E4143: 'CANC',
    0x41434157: 'WACA',
    0x544E5253: 'SRNT',
    0x434F4D44: 'DMOC',
    0x544E504C: 'LPNT',
    0x4143414B: 'KACA',
    0x434D5254: 'TRMC',
    0x544E5254: 'TRNT',
    0x544E4544: 'DENT',
    0x544E414C: 'LANT',
    0x4F4E4E41: 'ANNO',
    0x49474F4C: 'LOGI',
    0x5353454D: 'MESS',
}

# 日常广播类魔数，不必逐条记录 hexdump
ROUTINE_MAGICS = {0x434E4F4F, 0x434E414E, 0x434E4143, 0x4F4E4E41}

students = {}
previews = {}   # sip -> 当前正在重组的 LANT 帧
completed_preview_frames = {}  # sip -> 最近完整接收的帧序号
preview_policy_versions = {}   # sip -> 最近发送的 LPNT policy version
remote_views = {}  # sip -> RemoteViewSession
remote_controls = {}  # sip -> {'port': int, 'sock': socket.socket}
remote_view_failures = {}  # sip -> 最近失败时间；避免反复触发学生端编码器
remote_state_lock = threading.RLock()
last_status = {}  # (sip, key) -> 最近一条同类消息内容（重复降为 DEBUG，防止刷屏）
running = True
SELECTED_NETWORK = None


def hexdump(data, width=16):
    if data is None:
        return '<None>'
    lines = []
    for i in range(0, len(data), width):
        chunk = data[i:i+width]
        hex_part = ' '.join(f'{b:02x}' for b in chunk)
        ascii_part = ''.join(chr(b) if 32 <= b < 127 else '.' for b in chunk)
        lines.append(f'{i:04x}  {hex_part:<{width*3}} {ascii_part}')
    return '\n'.join(lines)


def magic_name(mag):
    return MAGIC_NAMES.get(mag, f'UNKNOWN(0x{mag:08X})')


def is_interesting(d, sip):
    """判断是否值得记录的数据包：非本机、非日常广播、或未知类型。"""
    if sip == ip:
        return False
    if len(d) < 4:
        return True
    mag = struct.unpack('<I', d[:4])[0]
    return mag not in ROUTINE_MAGICS


def get_ip():
    global SELECTED_NETWORK
    SELECTED_NETWORK = None
    override = os.environ.get('TEACHER_IP', '').strip()
    peer_hint = os.environ.get('TEACHER_PEER_IP', '').strip()
    network_hint = os.environ.get('TEACHER_NETWORK', '').strip()
    benchmark_net = ipaddress.ip_network('198.18.0.0/15')

    def usable(value):
        try:
            addr = ipaddress.ip_address(value)
        except ValueError:
            return False
        return (addr.version == 4
                and not addr.is_loopback
                and not addr.is_link_local
                and not addr.is_multicast
                and not addr.is_unspecified
                and addr not in benchmark_net)

    peer_address = None
    if peer_hint:
        try:
            peer_address = ipaddress.ip_address(peer_hint)
            if (peer_address.version != 4 or peer_address.is_unspecified
                    or peer_address.is_multicast):
                raise ValueError('必须是普通 IPv4 地址')
        except Exception as e:
            raise ValueError(f'TEACHER_PEER_IP 不是有效 IPv4 地址：{peer_hint}（{e}）') from e

    wanted_network = None
    if network_hint:
        try:
            wanted_network = ipaddress.ip_network(network_hint, strict=False)
            if wanted_network.version != 4:
                raise ValueError('必须是 IPv4 网段')
        except ValueError as e:
            raise ValueError(f'TEACHER_NETWORK 不是有效 IPv4 网段：{network_hint}') from e

    if override:
        if not usable(override):
            raise ValueError(f'TEACHER_IP 不是可用的 IPv4 地址：{override}')
        override_address = ipaddress.ip_address(override)
        if wanted_network and override_address not in wanted_network:
            raise ValueError(
                f'TEACHER_IP={override} 不属于 TEACHER_NETWORK={wanted_network}'
            )
        SELECTED_NETWORK = wanted_network
        logger.info('使用 TEACHER_IP 指定地址：%s', override)
        return override

    # 官方逻辑枚举所有本机 IPv4，并不会按网卡名称排除虚拟接口。这里同样
    # 保留全部可用地址；可通过 TEACHER_NETWORK 选择所需网段。
    if os.name == 'nt':
        ps_script = (
            "$ErrorActionPreference='Stop'; "
            "foreach($nic in [System.Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces()) { "
            "if($nic.OperationalStatus -ne [System.Net.NetworkInformation.OperationalStatus]::Up) { continue }; "
            "$props=$nic.GetIPProperties(); $gateway=$false; "
            "foreach($gw in $props.GatewayAddresses) { "
            "if($gw.Address.AddressFamily -eq [System.Net.Sockets.AddressFamily]::InterNetwork) { "
            "$gateway=$true; break } }; "
            "foreach($addr in $props.UnicastAddresses) { "
            "if($addr.Address.AddressFamily -ne [System.Net.Sockets.AddressFamily]::InterNetwork) { continue }; "
            "\"{0}`t{1}`t{2}`t{3}\" -f "
            "$addr.Address.IPAddressToString,$nic.Name,$gateway,$addr.PrefixLength } }"
        )
        try:
            completed = subprocess.run(
                ['powershell', '-NoProfile', '-Command', ps_script],
                capture_output=True,
                text=True,
                encoding='utf-8',
                errors='replace',
                timeout=8,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            candidates = []
            for line in completed.stdout.splitlines():
                parts = line.strip().split('\t')
                if len(parts) != 4 or not usable(parts[0]):
                    continue
                candidate, alias, has_gateway, prefix_text = parts
                addr = ipaddress.ip_address(candidate)
                prefix = int(prefix_text)
                candidate_network = ipaddress.ip_network(
                    f'{candidate}/{prefix}', strict=False)
                if wanted_network and addr not in wanted_network:
                    continue
                gateway = has_gateway.lower() == 'true'
                score = 100 if gateway else 0
                score += 20 if addr.is_private else 0
                if peer_address is not None and peer_address in candidate_network:
                    score += 1000
                # 在同分情况下保留 PowerShell 的枚举顺序，避免地址字符串排序
                # 意外改变选择结果。
                candidates.append((score, candidate, alias, candidate_network, gateway))
            if candidates:
                logger.info('可用 IPv4 候选：%s', '; '.join(
                    f'{candidate}/{network.prefixlen}（{alias}，默认网关={gateway}）'
                    for score, candidate, alias, network, gateway in candidates))
                selected_item = max(enumerate(candidates),
                                    key=lambda item: (item[1][0], -item[0]))[1]
                _, selected, alias, selected_network, _ = selected_item
                SELECTED_NETWORK = selected_network
                if peer_address and peer_address in selected_network:
                    logger.info('按 TEACHER_PEER_IP=%s 的直连网段选择地址：%s（%s，网段=%s）',
                                peer_hint, selected, alias, selected_network)
                else:
                    logger.info('自动选择局域网地址：%s（%s，网段=%s）',
                                selected, alias, selected_network)
                    if peer_address:
                        logger.warning(
                            'TEACHER_PEER_IP=%s 不在所选直连网段 %s；组播发现通常不会跨越路由器',
                            peer_hint, selected_network)
                return selected
            if wanted_network:
                raise RuntimeError(f'没有找到属于 TEACHER_NETWORK={wanted_network} 的本机地址')
        except Exception as e:
            if wanted_network:
                raise
            logger.warning('枚举 Windows 网卡失败，将使用路由探测：%s', e)

    # UDP connect 只查询本机路由，不会真正向目标发送数据。优先探测
    # 指定同端，其次探测本程序使用的组播路由；外网地址只作最后尝试。
    # 这样在只有局域网、没有默认网关时也能正常启动。
    route_targets = []
    if peer_hint:
        route_targets.append((peer_hint, PORT, 'TEACHER_PEER_IP'))
    route_targets.extend([
        (MCAST, PORT, '组播'),
        ('8.8.8.8', 80, '默认路由'),
    ])
    route_errors = []
    for route_target, route_port, route_name in route_targets:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect((route_target, route_port))
            selected = s.getsockname()[0]
            if not usable(selected):
                raise RuntimeError(f'得到不可用地址 {selected}')
            if wanted_network and ipaddress.ip_address(selected) not in wanted_network:
                raise RuntimeError(
                    f'地址 {selected} 不属于 TEACHER_NETWORK={wanted_network}'
                )
            SELECTED_NETWORK = wanted_network
            logger.info('通过%s路由选择地址：%s', route_name, selected)
            return selected
        except OSError as e:
            route_errors.append(f'{route_name} {route_target}: {e}')
            logger.warning('%s路由探测失败：%s', route_name, e)
        except RuntimeError as e:
            route_errors.append(f'{route_name} {route_target}: {e}')
            logger.warning('%s路由探测忽略：%s', route_name, e)
        finally:
            s.close()

    # 极端情况下 Windows 网卡枚举和路由查询都可能失败，再从
    # 主机名解析结果中选一个可用局域网地址。
    hostname_candidates = []
    try:
        for info in socket.getaddrinfo(
                socket.gethostname(), None, socket.AF_INET, socket.SOCK_DGRAM):
            candidate = info[4][0]
            if candidate not in hostname_candidates and usable(candidate):
                hostname_candidates.append(candidate)
    except OSError as e:
        logger.warning('主机名 IPv4 解析失败：%s', e)

    if wanted_network:
        hostname_candidates = [
            candidate for candidate in hostname_candidates
            if ipaddress.ip_address(candidate) in wanted_network
        ]
    if hostname_candidates:
        selected = hostname_candidates[0]
        SELECTED_NETWORK = wanted_network
        logger.info('通过主机名解析选择局域网地址：%s（候选=%s）',
                    selected, ', '.join(hostname_candidates))
        return selected

    detail = '; '.join(route_errors) or '未找到可用 IPv4 地址'
    raise RuntimeError(
        f'无法自动选择本机局域网 IP（{detail}）。'
        '请设置 TEACHER_IP，例如：'
        'set TEACHER_IP=192.168.52.132'
    )


ip = get_ip()


def get_channel_id():
    raw = os.environ.get('TEACHER_CHANNEL', '1').strip()
    try:
        channel = int(raw, 0)
    except ValueError as e:
        raise ValueError(f'TEACHER_CHANNEL 不是有效整数：{raw}') from e
    if not 1 <= channel <= 32:
        raise ValueError('TEACHER_CHANNEL 必须在 1 到 32 之间')
    return channel


CHANNEL_ID = get_channel_id()


def get_env_int(name, default, minimum=0, maximum=0xFFFF):
    raw = os.environ.get(name, str(default)).strip()
    try:
        value = int(raw, 0)
    except ValueError as e:
        raise ValueError(f'{name} 不是有效整数：{raw}') from e
    if not minimum <= value <= maximum:
        raise ValueError(f'{name} 必须在 {minimum} 到 {maximum} 之间')
    return value


# V6 的连续桌面观看走 TCP/UMSP；4806 是原版默认通信端口。
TCP_COMM_MODE = get_env_int('TEACHER_TCP_MODE', 1, 0, 1)
TCP_COMM_PORT = get_env_int('TEACHER_TCP_PORT', 4806, 1, 0xFFFF)
# 远控接收端口位于学生机上。0 表示每次从动态端口段随机选择，避免和
# 学生端自身服务或上一次异常退出残留的接收线程争用固定端口。
CONTROL_PORT = get_env_int('TEACHER_CONTROL_PORT', 0, 0, 0xFFFF)
# 官方协议：0=Share（双方可操作），1=Monitor，2=Control Student（额外锁定学生输入）。
# 官方 control 分支会先初始化输入 Hook；默认使用 mode=2，确保键盘模拟路径已初始化。
# 如需保留学生端本地输入，可显式设置 TEACHER_CONTROL_MODE=0。
CONTROL_MODE = get_env_int('TEACHER_CONTROL_MODE', 2, 0, 2)
REMOTE_CONTROL_ENABLED = os.environ.get('TEACHER_ENABLE_REMOTE_CONTROL', '1').strip() != '0'
VIEW_START_DELAY = get_env_int('TEACHER_VIEW_START_DELAY_MS', 0, 0, 10000) / 1000.0
VIEW_FAILURE_COOLDOWN = get_env_int('TEACHER_VIEW_COOLDOWN', 60, 5, 3600)
REMOTE_VIEW_DIR = os.path.join(LOG_DIR, 'teacher_remote_view')


def get_session_endpoint(channel):
    """按教师端公式计算频道对应的会话组播地址和 UDP 端口。"""
    return (f'{SESSION_MCAST_PREFIX}.{channel + 1}.1',
            SESSION_BASE_PORT + channel * SESSION_PORT_STRIDE)


SMCAST, SPORT = get_session_endpoint(CHANNEL_ID)
VIEW_LOCAL_PORT = get_env_int('TEACHER_VIEW_LOCAL_PORT', SPORT, 1, 0xFFFF)
VIEW_PEER_PORT = get_env_int('TEACHER_VIEW_PEER_PORT', SPORT, 1, 0xFFFF)
DIRECT_PEER_IP = os.environ.get('TEACHER_PEER_IP', '').strip() or None

def build_announce_targets(group, port):
    """同时生成组播、本网段广播和可选定向发现目标。"""
    targets = []

    def add(host):
        host_text = str(host)
        target = (host_text, port)
        if host_text != ip and target not in targets:
            targets.append(target)

    add(group)

    # VMware NAT 和仅主机网络都是独立二层网段。组播被虚拟交换
    # 机过滤时，子网广播仍能到达同一 VMnet 的宿主机或其他虚拟机。
    if (SELECTED_NETWORK is not None
            and SELECTED_NETWORK.prefixlen <= 30
            and ipaddress.ip_address(ip).is_private):
        add(SELECTED_NETWORK.broadcast_address)

        # VMware 默认把 VMnet 宿主虚拟网卡放在网段第一个可用
        # 地址。单播补发可覆盖宿主端防火墙放行单播但限制组播/广播的情况。
        host_candidate = SELECTED_NETWORK.network_address + 1
        add(host_candidate)

    if DIRECT_PEER_IP:
        add(DIRECT_PEER_IP)
    return targets


MAIN_ANNOUNCE_TARGETS = build_announce_targets(MCAST, PORT)
SESSION_ANNOUNCE_TARGETS = build_announce_targets(SMCAST, SPORT)

sock = socket.socket(2, 2)
sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
sock.bind(('', PORT))
sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                struct.pack('4s4s', socket.inet_aton(MCAST), socket.inet_aton(ip)))
sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(ip))
sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 32)
logger.info('主 socket 就绪：%s:%d', MCAST, PORT)

sock2 = socket.socket(2, 2)
sock2.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
sock2.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
sock2.bind(('', SPORT))
sock2.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                 struct.pack('4s4s', socket.inet_aton(SMCAST), socket.inet_aton(ip)))
sock2.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(ip))
sock2.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 32)
logger.info('会话 socket 就绪：%s:%d', SMCAST, SPORT)

logger.info('Teacher %s channel=%d started on %s:%d + %s:%d',
            ip, CHANNEL_ID, MCAST, PORT, SMCAST, SPORT)
logger.info('发现宣告已启用：NANC（普通频道）+ CANC（自动连接）')
logger.info('主发现目标：%s', ', '.join(
    f'{host}:{port}' for host, port in MAIN_ANNOUNCE_TARGETS))
logger.info('会话发现目标：%s', ', '.join(
    f'{host}:{port}' for host, port in SESSION_ANNOUNCE_TARGETS))
if SELECTED_NETWORK is None:
    logger.warning('未获取到所选网卡的子网掩码，未启用自动子网广播；'
                   '可设置 TEACHER_NETWORK，例如 192.168.52.0/24')


def send_to_targets(out_sock, packet, targets, label):
    """向一组宣告目标发送同一数据包，单个目标失败不影响其他目标。"""
    failures = []
    sent = 0
    for target in targets:
        try:
            out_sock.sendto(packet, target)
            sent += 1
        except OSError as e:
            failures.append(f'{target[0]}:{target[1]}（{e}）')
    if failures:
        logger.warning('[%s] 部分目标发送失败：%s', label, '; '.join(failures))
    if not sent:
        raise OSError(f'{label} 的全部发送目标均失败')
    return sent


def oonc():
    global oonc_seq
    pkt = (struct.pack('<II', 0x434E4F4F, 0x10000)
           + struct.pack('<I', 16)
           + TGUID.bytes_le
           + socket.inet_aton(ip)
           + struct.pack('<III', 1, 1, oonc_seq))
    oonc_seq += 1
    return pkt


def get_teacher_name_field():
    name = os.environ.get('TEACHER_NAME', '1')[:31] or '1'
    nw = (name + '\x00').encode('utf-16-le')
    name_chars = len(nw) // 2 - 1
    return nw, name_chars


def nanc():
    """构造普通频道选择模式使用的教师宣告。"""
    nw, name_chars = get_teacher_name_field()
    af = (name_chars << 17) | CHANNEL_ID
    body = struct.pack('<I', af) + socket.inet_aton(ip) + nw
    declared_length = 11 + name_chars * 2
    body += b'\x00' * (declared_length - len(body))
    return (struct.pack('<III', 0x434E414E, 0x10000, len(body))
            + TGUID.bytes_le
            + body)


def canc():
    """构造自动连接模式使用的教师宣告。"""
    nw, name_chars = get_teacher_name_field()
    af = (name_chars << 17) | CHANNEL_ID
    channel_mask = 1 << (CHANNEL_ID - 1)
    body = (struct.pack('<I', af)
            + socket.inet_aton(ip)
            + struct.pack('<II', channel_mask, 1)
            + nw)
    if len(body) > 84:
        raise ValueError('TEACHER_NAME 编码后超过 CANC 负载上限')
    body += b'\x00' * (84 - len(body))
    return (struct.pack('<III', 0x434E4143, 0x10000, len(body))
            + TGUID.bytes_le
            + body)


def waca(sip):
    return (struct.pack('<III', 0x41434157, 0x10000, 8)
            + TGUID.bytes_le
            + socket.inet_aton(ip)
            + struct.pack('<I', CHANNEL_ID))


def request_preview(sip):
    """通过一次 LPNT 关/开切换，立即请求新的预览帧。"""
    version = preview_policy_versions.get(sip, 3)
    stop_version = version + 1
    start_version = version + 2
    preview_policy_versions[sip] = start_version
    try:
        sock.sendto(build_lpnt(stop_version, False), (sip, PORT))
        time.sleep(0.05)
        sock.sendto(build_lpnt(start_version, True), (sip, PORT))
        logger.info('[Preview] LPNT restart -> %s, versions=%d/%d',
                    sip, stop_version, start_version)
    except Exception as e:
        logger.error('[Preview] LPNT restart 发送给 %s 失败：%s', sip, e, exc_info=True)


def build_mess_packet(sip, payload):
    """构造单接收者 MESS；recipient IP 使用协议中的原始网络序字节。"""
    socket.inet_aton(sip)
    return (struct.pack('<III', 0x5353454D, 1, 1)
            + socket.inet_aton(sip)
            + payload)


def build_command_transaction(payload):
    """构造 CCommandTransaction 使用的 COMD 外层。"""
    if len(payload) > 0x800:
        raise ValueError('CCommandTransaction payload 不能超过 2048 字节')
    packet = (struct.pack('<III', 0x434F4D44, 0x10000,
                          len(payload) + 13)
              + uuid.uuid4().bytes_le
              + struct.pack('<I', 20000)
              + socket.inet_aton(ip)
              + struct.pack('<I', len(payload))
              + payload
              + b'\x00')
    if len(packet) != len(payload) + 41:
        raise AssertionError('COMD 命令事务长度错误')
    return packet


def build_remote_view_payload(sip):
    """构造远程观看 feature 8 的 617 字节内部负载。"""
    params = bytearray(604)
    struct.pack_into('<I', params, 0, 0)  # RemoteWithVoice
    params[4:8] = socket.inet_aton(ip)
    # 这里是教师会话/桌面监控端点，不是学生端的 TCP 服务端口 4806。
    struct.pack_into('<H', params, 8, VIEW_LOCAL_PORT)
    params[10:14] = socket.inet_aton(ip)
    struct.pack_into('<H', params, 14, VIEW_PEER_PORT)
    struct.pack_into('<IIIIIIII', params, 36,
                     1,      # NetworkType
                     1,      # ShowMonitorControlMessage
                     20480,  # MaxSendSpeed
                     1,      # RepairMode
                     1440,   # MaxPacketSize
                     25,     # FrameLimit
                     75,     # CaptureQuality
                     1)      # TcpCommMode
    params[68:72] = socket.inet_aton(sip)
    struct.pack_into('<III', params, 72, 5, 12, 16)
    payload = struct.pack('<III', 617, 8, 0x80000000) + params + b'\x00'
    if len(payload) != 617:
        raise AssertionError(f'feature 8 长度错误：{len(payload)}')
    return payload


def build_remote_view_stop_payload():
    return struct.pack('<III', 13, 0, 0) + b'\x00'


def send_remote_view_feature(sip, enabled=True):
    payload = (build_remote_view_payload(sip) if enabled
               else build_remote_view_stop_payload())
    packet = build_mess_packet(sip, payload)
    sock2.sendto(packet, (sip, SPORT))
    logger.info('[RemoteView] feature %s -> %s:%d, payload=%d, mess=%d',
                'start' if enabled else 'stop', sip, SPORT,
                len(payload), len(packet))


class RemoteViewSession:
    """V6 TCP/UMSP channel 10 接收器及 libTDDesk2 桌面帧重组器。"""

    UMSP_VERSION = 0x10000
    UMSP_SELECT_MAGIC = 0x4F434853  # wire: SHCO
    UMSP_DATA_MAGIC = 0x43504B54    # wire: TKPC (代码常量名 TCPK)
    DESK_CHANNEL = 10
    MAX_FRAME_SIZE = 0x241800

    def __init__(self, sip, port):
        self.sip = sip
        self.port = port
        self.stop_event = threading.Event()
        self.connected_event = threading.Event()
        self.conn = None
        self.thread = None
        self.fragments = {}
        self.frame_count = 0
        self.control_record_count = 0
        self.remote_cursor = None
        self.remote_cursor_version = 0
        self.local_cursor = None
        self.local_cursor_version = 0
        self.last_local_cursor_at = 0.0
        self.last_cursor_log = 0.0
        self.player = None
        self.player_format = None
        self.player_kind = None
        self.player_size = None
        self.viewer_thread = None
        self.player_unavailable = False
        self.interactive_requested = False
        self.dump_stream = os.environ.get('TEACHER_VIEW_DUMP', '0').strip() == '1'
        self.base_name = sip.replace('.', '_')
        self.session_tag = time.strftime('%Y%m%d-%H%M%S')

    def start(self):
        self.thread = threading.Thread(
            target=self.run, name=f'view-{self.base_name}', daemon=True
        )
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        conn = self.conn
        if conn is not None:
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                conn.close()
            except OSError:
                pass
        self._stop_player()

    def enable_interactive_player(self):
        """立即退出纯播放窗口，下一帧改用带输入绑定的内嵌窗口。"""
        self.interactive_requested = True
        if self.player_kind in ('ffplay', 'opencv-h264'):
            self._stop_player()

    def _connect(self):
        conn = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        conn.settimeout(2.5)
        try:
            conn.bind((ip, 0))
            conn.connect((self.sip, self.port))
            hello = struct.pack('<IIIII', self.UMSP_VERSION,
                                self.UMSP_SELECT_MAGIC, 8, 1,
                                self.DESK_CHANNEL)
            conn.sendall(hello)
            conn.settimeout(1.0)
            self.conn = conn
            self.connected_event.set()
            with remote_state_lock:
                remote_view_failures.pop(self.sip, None)
            logger.info('[RemoteView] TCP 已连接 %s:%d，SHCO channel=%d',
                        self.sip, self.port, self.DESK_CHANNEL)
            return conn
        except OSError:
            conn.close()
            raise

    def run(self):
        try:
            # 立即订阅 channel 10，避免错过编码器最初的 SPS/PPS/IDR。
            if self.stop_event.wait(VIEW_START_DELAY):
                return
            conn = self._connect()
            stream = bytearray()
            while running and not self.stop_event.is_set():
                try:
                    chunk = conn.recv(65536)
                except socket.timeout:
                    continue
                if not chunk:
                    raise ConnectionError('学生端关闭 TCP 连接')
                stream.extend(chunk)
                while len(stream) >= 12:
                    version, magic, payload_len = struct.unpack_from('<III', stream)
                    if payload_len > self.MAX_FRAME_SIZE + 0x10000:
                        raise ValueError(f'UMSP payload 过大：{payload_len}')
                    packet_len = 12 + payload_len
                    if len(stream) < packet_len:
                        break
                    payload = bytes(stream[12:packet_len])
                    del stream[:packet_len]
                    if version != self.UMSP_VERSION:
                        logger.warning('[RemoteView] UMSP version=%#x（预期 %#x）',
                                       version, self.UMSP_VERSION)
                    if magic != self.UMSP_DATA_MAGIC:
                        logger.debug('[RemoteView] 忽略 UMSP magic=%#x len=%d',
                                     magic, payload_len)
                        continue
                    if len(payload) < 4:
                        logger.warning('[RemoteView] TCPK payload 过短：%d', len(payload))
                        continue
                    channel = struct.unpack_from('<I', payload)[0]
                    if channel == self.DESK_CHANNEL:
                        self._handle_fragment(payload[4:])
                    else:
                        logger.debug('[RemoteView] 忽略 channel=%d len=%d',
                                     channel, len(payload) - 4)
        except Exception as e:
            if not self.stop_event.is_set():
                with remote_state_lock:
                    remote_view_failures[self.sip] = time.monotonic()
                logger.error('[RemoteView] %s 接收结束：%s', self.sip, e,
                             exc_info=True)
                print(f'[观看] {self.sip} 接收失败：{e}')
                print(f'[观看] 已停止请求；{VIEW_FAILURE_COOLDOWN} 秒内不会再次启动，避免学生端反复闪退')
                try:
                    send_remote_view_feature(self.sip, False)
                except OSError as stop_error:
                    logger.warning('[RemoteView] 向 %s 发送失败清理包失败：%s',
                                   self.sip, stop_error)
        finally:
            self.stop()
            with remote_state_lock:
                if remote_views.get(self.sip) is self:
                    remote_views.pop(self.sip, None)
            logger.info('[RemoteView] %s 会话退出，共完成 %d 帧',
                        self.sip, self.frame_count)

    def _handle_fragment(self, data):
        if len(data) < 12:
            logger.warning('[RemoteView] 桌面分片过短：%d', len(data))
            return
        frame_seq, offset, total = struct.unpack_from('<III', data)
        fragment = data[12:]
        if not 1 <= total <= self.MAX_FRAME_SIZE:
            logger.warning('[RemoteView] 非法桌面帧大小：seq=%d total=%d',
                           frame_seq, total)
            return
        if offset > total or len(fragment) > total - offset:
            logger.warning('[RemoteView] 非法分片：seq=%d off=%d len=%d total=%d',
                           frame_seq, offset, len(fragment), total)
            return
        state = self.fragments.get(frame_seq)
        if state is None or state['total'] != total:
            state = {
                'total': total,
                'data': bytearray(total),
                'seen': bytearray(total),
                'received': 0,
            }
            self.fragments[frame_seq] = state
            if len(self.fragments) > 4:
                oldest = next(iter(self.fragments))
                if oldest != frame_seq:
                    self.fragments.pop(oldest, None)
        end = offset + len(fragment)
        new_bytes = len(fragment) - sum(state['seen'][offset:end])
        state['data'][offset:end] = fragment
        state['seen'][offset:end] = b'\x01' * len(fragment)
        state['received'] += new_bytes
        if state['received'] == total:
            record = bytes(state['data'])
            self.fragments.pop(frame_seq, None)
            self._handle_record(frame_seq, record)

    def _handle_record(self, frame_seq, record):
        if len(record) < 64:
            self.control_record_count += 1
            if len(record) >= 16 and record[:4] == b'SPUC':
                record_size, timestamp, packed_position = struct.unpack_from(
                    '<III', record, 4
                )
                cursor = (packed_position & 0xFFFF,
                          (packed_position >> 16) & 0xFFFF)
                if record_size == 16 and cursor != self.remote_cursor:
                    self.remote_cursor = cursor
                    self.remote_cursor_version += 1
                    with remote_state_lock:
                        control_active = self.sip in remote_controls
                    now = time.monotonic()
                    if control_active and now - self.last_cursor_log >= 0.1:
                        self.last_cursor_log = now
                        logger.info('[RemoteControl] 学生端光标 -> %s (%d,%d) ts=%d',
                                    self.sip, cursor[0], cursor[1], timestamp)
            if self.control_record_count == 1 or self.control_record_count % 100 == 0:
                logger.info('[RemoteView] 控制记录 count=%d seq=%d len=%d data=%s',
                            self.control_record_count, frame_seq, len(record),
                            record.hex(' '))
            return
        magic, declared_size, timestamp = struct.unpack_from('<III', record)
        encoded_rect = struct.unpack_from('<iiii', record, 12)
        visible_rect = struct.unpack_from('<iiii', record, 28)
        frame_type = struct.unpack_from('<I', record, 44)[0]
        payload = record[64:]
        width = abs(encoded_rect[2] - encoded_rect[0])
        height = abs(encoded_rect[3] - encoded_rect[1])
        visible_width = abs(visible_rect[2] - visible_rect[0])
        visible_height = abs(visible_rect[3] - visible_rect[1])
        if not width or not height:
            width = visible_width
            height = visible_height
        if not 0 < visible_width <= width:
            visible_width = width
        if not 0 < visible_height <= height:
            visible_height = height
        self.frame_count += 1
        os.makedirs(REMOTE_VIEW_DIR, exist_ok=True)

        if magic == 0x46524848:  # wire HHRF, H.264 Annex-B
            self._write_player('h264', payload, width, height,
                               visible_width, visible_height)
            if self.dump_stream or self.player_unavailable:
                path = os.path.join(REMOTE_VIEW_DIR,
                                    f'remote_{self.base_name}_{self.session_tag}.h264')
                with open(path, 'ab') as f:
                    f.write(payload)
            codec = 'H264'
        elif magic == 0x46524A48:  # wire HJRF, JPEG
            soi = payload.find(b'\xff\xd8')
            jpeg = payload[soi:] if soi >= 0 else payload
            path = os.path.join(REMOTE_VIEW_DIR,
                                f'remote_{self.base_name}_latest.jpg')
            with open(path, 'wb') as f:
                f.write(jpeg)
            self._write_player('mjpeg', jpeg, width, height,
                               visible_width, visible_height)
            codec = 'JPEG'
        elif magic == 0x46524D48:  # wire HMRF, legacy
            path = os.path.join(REMOTE_VIEW_DIR,
                                f'remote_{self.base_name}_latest.hmrf')
            with open(path, 'wb') as f:
                f.write(record)
            codec = 'HMRF'
        else:
            logger.warning('[RemoteView] 未知桌面记录 magic=%#x seq=%d len=%d',
                           magic, frame_seq, len(record))
            return

        if self.frame_count == 1 or self.frame_count % 100 == 0:
            logger.info('[RemoteView] %s %s frame=%d seq=%d type=%d '
                        'record=%d declared=%d ts=%d encoded=%s visible=%s',
                        self.sip, codec, self.frame_count, frame_seq, frame_type,
                        len(record), declared_size, timestamp,
                        encoded_rect, visible_rect)

    def _write_player(self, fmt, data, width, height,
                      visible_width=None, visible_height=None):
        if not data or self.player_unavailable:
            return
        output_width = visible_width or width
        output_height = visible_height or height
        wanted_size = (output_width, output_height)
        video_filter = ('shuffleplanes=0:2:1:3,'
                        f'crop={output_width}:{output_height}:0:0')
        if (self.player is None or self.player_format != fmt
                or (self.player_kind == 'opencv-h264'
                    and self.player_size != wanted_size)
                or (self.player_kind == 'pillow-h264'
                    and self.player_size != wanted_size)):
            self._stop_player()
            # H.264 从首帧开始固定使用内嵌窗口。观看切换到控制时复用同一个
            # 解码器，避免在码流中途重启而错过 SPS/PPS/IDR 后永久黑屏。
            if not self._start_opencv_player(
                    fmt, width, height, output_width, output_height,
                    interactive=(fmt == 'h264')):
                self.player_unavailable = True
                logger.warning('[RemoteView] 实时播放器不可用；帧保存在 %s',
                               REMOTE_VIEW_DIR)
                return
        if self.player_kind == 'opencv-jpeg':
            try:
                import cv2
                import numpy as np
                frame = cv2.imdecode(np.frombuffer(data, dtype=np.uint8),
                                     cv2.IMREAD_COLOR)
                if frame is not None:
                    cv2.imshow(f'学生屏幕 {self.sip}', frame)
                    cv2.waitKey(1)
            except Exception as e:
                logger.warning('[RemoteView] OpenCV JPEG 显示失败：%s', e)
                self.player_unavailable = True
            return
        try:
            self.player.stdin.write(data)
            self.player.stdin.flush()
        except (BrokenPipeError, OSError, AttributeError):
            logger.warning('[RemoteView] 视频解码器管道已关闭，停止播放器重启')
            self.player_unavailable = True
            self._stop_player()

    def _start_opencv_player(self, fmt, width, height,
                             output_width=None, output_height=None,
                             interactive=False):
        try:
            output_width = output_width or width
            output_height = output_height or height
            if fmt == 'mjpeg':
                import cv2  # noqa: F401
                self.player = 'opencv-jpeg'
                self.player_format = fmt
                self.player_kind = 'opencv-jpeg'
                self.player_size = (output_width, output_height)
                logger.info('[RemoteView] 使用 OpenCV 显示 JPEG：%s', self.sip)
                return True
            if width <= 0 or height <= 0:
                raise ValueError(f'无效画面尺寸 {width}x{height}')
            import imageio_ffmpeg
            ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
            try:
                if interactive:
                    raise ImportError('远控模式使用内嵌窗口')
                import cv2  # noqa: F401
                pixel_format = 'bgr24'
                player_kind = 'opencv-h264'
                reader = self._opencv_h264_reader
                display_name = 'OpenCV'
            except ImportError:
                import tkinter  # noqa: F401
                from PIL import ImageTk  # noqa: F401
                pixel_format = 'rgb24'
                player_kind = 'pillow-h264'
                reader = self._pillow_h264_reader
                display_name = 'Pillow/Tkinter'
            self.player = subprocess.Popen(
                [ffmpeg, '-loglevel', 'error', '-flags', 'low_delay',
                 '-threads', '1',
                 '-probesize', '32', '-analyzeduration', '0',
                 '-f', 'h264', '-i', 'pipe:0',
                 '-an', '-vf',
                 f'shuffleplanes=0:2:1:3,'
                 f'crop={output_width}:{output_height}:0:0',
                 '-f', 'rawvideo', '-pix_fmt', pixel_format, 'pipe:1'],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=0,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            )
            self.player_format = fmt
            self.player_kind = player_kind
            self.player_size = (output_width, output_height)
            player = self.player
            self.viewer_thread = threading.Thread(
                target=reader,
                args=(player, output_width, output_height),
                name=f'view-ui-{self.base_name}', daemon=True,
            )
            self.viewer_thread.start()
            threading.Thread(
                target=self._ffmpeg_stderr_reader,
                args=(player,), name=f'view-ffmpeg-{self.base_name}', daemon=True,
            ).start()
            logger.info('[RemoteView] 使用 bundled FFmpeg + %s 显示 H264：%s '
                        'encoded=%dx%d visible=%dx%d', display_name, self.sip,
                        width, height, output_width, output_height)
            return True
        except Exception as e:
            logger.warning('[RemoteView] OpenCV/FFmpeg 播放器启动失败：%s', e,
                           exc_info=True)
            self.player = None
            self.player_kind = None
            return False

    def _ffmpeg_stderr_reader(self, player):
        count = 0
        try:
            while player is self.player and player.stderr:
                raw = player.stderr.readline()
                if not raw:
                    return
                count += 1
                if count <= 20 or count % 100 == 0:
                    message = raw.decode('utf-8', errors='replace').strip()
                    if message:
                        logger.warning('[RemoteView] FFmpeg：%s', message)
        except (OSError, AttributeError):
            pass

    def _pillow_h264_reader(self, player, width, height):
        frame_size = width * height * 3
        root = None
        closed = threading.Event()
        try:
            import queue
            import tkinter as tk
            from PIL import ImageDraw, ImageTk
            frames = queue.Queue(maxsize=1)
            reader_done = threading.Event()

            def read_decoded_frames():
                try:
                    while not self.stop_event.is_set() and player is self.player:
                        chunks = bytearray()
                        while len(chunks) < frame_size:
                            chunk = player.stdout.read(frame_size - len(chunks))
                            if not chunk:
                                return
                            chunks.extend(chunk)
                        try:
                            frames.get_nowait()
                        except queue.Empty:
                            pass
                        try:
                            frames.put_nowait(bytes(chunks))
                        except queue.Full:
                            pass
                finally:
                    reader_done.set()

            root = tk.Tk()
            label = tk.Label(root, text='正在等待视频画面...', width=60,
                             height=20, borderwidth=0, highlightthickness=0,
                             padx=0, pady=0, takefocus=True,
                             bg='black', fg='white', cursor='none')
            label.pack()
            root.protocol('WM_DELETE_WINDOW', closed.set)
            last_move_time = [0.0]
            last_control_state = [None]
            displayed_image_size = [None]
            blocked_gui_keys = {0x12, 0x5B, 0x5C}  # Alt、左/右 Windows 键

            def control_active():
                with remote_state_lock:
                    return self.sip in remote_controls

            def normalized_mouse(event):
                image_size = displayed_image_size[0]
                if image_size is None:
                    image_size = (label.winfo_width(), label.winfo_height())
                image_width = max(1, image_size[0] - 1)
                image_height = max(1, image_size[1] - 1)
                x = min(max(event.x, 0), image_width)
                y = min(max(event.y, 0), image_height)
                normalized_x = round(x * 65535 / image_width)
                normalized_y = round(y * 65535 / image_height)
                source_x = round(normalized_x * max(0, width - 1) / 65535)
                source_y = round(normalized_y * max(0, height - 1) / 65535)
                return normalized_x, normalized_y, source_x, source_y

            def focus_control_window():
                try:
                    root.lift()
                    root.focus_force()
                    label.focus_set()
                except tk.TclError:
                    pass

            def mouse_event(action, event, data=0):
                if not control_active():
                    return None
                try:
                    x, y, source_x, source_y = normalized_mouse(event)
                    self.local_cursor = (source_x, source_y)
                    self.local_cursor_version += 1
                    self.last_local_cursor_at = time.monotonic()
                    send_remote_mouse(self.sip, action, x, y, data)
                    if action.endswith('down'):
                        focus_control_window()
                except Exception as e:
                    logger.warning('[RemoteControl] 窗口鼠标事件失败：%s', e)
                return 'break'

            def mouse_move(event):
                if not control_active():
                    return None
                now = time.monotonic()
                if now - last_move_time[0] < 1 / 120:
                    return 'break'
                last_move_time[0] = now
                return mouse_event('move', event)

            def mouse_wheel(event):
                return mouse_event('wheel', event, int(event.delta or 0))

            extended_keys = {
                'Left', 'Right', 'Up', 'Down', 'Home', 'End', 'Prior',
                'Next', 'Insert', 'Delete', 'Control_R', 'Alt_R',
                'KP_Enter', 'Num_Lock', 'Print', 'Cancel',
            }

            def key_event(event, key_up):
                if not control_active():
                    return None
                try:
                    virtual_key = int(event.keycode) & 0xFFFF
                    if virtual_key in blocked_gui_keys:
                        logger.info('[RemoteControl] 已拦截系统修饰键 vk=%#x',
                                    virtual_key)
                        return 'break'
                    logger.info('[RemoteControl] 窗口按键 %s keysym=%s '
                                'keycode=%#x',
                                'up' if key_up else 'down', event.keysym,
                                virtual_key)
                    send_remote_key(self.sip, virtual_key, key_up=key_up,
                                    extended=event.keysym in extended_keys)
                except Exception as e:
                    logger.warning('[RemoteControl] 窗口键盘事件失败：%s', e)
                return 'break'

            # Tk 会被 Windows 输入法吞掉部分字母键（尤其是中文输入法状态下）。
            # 远控时安装低级键盘钩子，直接使用系统提供的 VK/扫描码/按键状态。
            keyboard_hook_handle = [None]
            keyboard_hook_callback = [None]

            def install_keyboard_hook():
                if os.name != 'nt' or keyboard_hook_handle[0] is not None:
                    return
                try:
                    import ctypes
                    from ctypes import wintypes
                    user32 = ctypes.windll.user32
                    kernel32 = ctypes.windll.kernel32
                    WH_KEYBOARD_LL = 13
                    WM_KEYDOWN = 0x0100
                    WM_KEYUP = 0x0101
                    WM_SYSKEYDOWN = 0x0104
                    WM_SYSKEYUP = 0x0105
                    LLKHF_EXTENDED = 0x01
                    LLKHF_INJECTED = 0x10

                    class KBDLLHOOKSTRUCT(ctypes.Structure):
                        _fields_ = [
                            ('vkCode', wintypes.DWORD),
                            ('scanCode', wintypes.DWORD),
                            ('flags', wintypes.DWORD),
                            ('time', wintypes.DWORD),
                            ('dwExtraInfo', ctypes.c_void_p),
                        ]

                    callback_type = ctypes.WINFUNCTYPE(
                        ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM,
                        wintypes.LPARAM)

                    def keyboard_hook_proc(code, message, lparam):
                        try:
                            if code >= 0 and control_active():
                                info = ctypes.cast(
                                    lparam, ctypes.POINTER(KBDLLHOOKSTRUCT)
                                ).contents
                                if not (info.flags & LLKHF_INJECTED):
                                    vk = int(info.vkCode) & 0xFFFF
                                    key_up = message in (WM_KEYUP, WM_SYSKEYUP)
                                    if vk in blocked_gui_keys:
                                        logger.info(
                                            '[RemoteControl] 全局钩子拦截系统键 vk=%#x',
                                            vk)
                                        return 1
                                    scan = int(info.scanCode) & 0xFFFF
                                    extended = bool(info.flags & LLKHF_EXTENDED)
                                    logger.info(
                                        '[RemoteControl] 全局按键 %s vk=%#x scan=%#x flags=%#x',
                                        'up' if key_up else 'down', vk, scan,
                                        int(info.flags))
                                    send_remote_key(
                                        self.sip, vk, key_up=key_up,
                                        scan_code=(scan or None), extended=extended)
                                    return 1
                        except Exception as e:
                            logger.warning('[RemoteControl] 全局键盘钩子失败：%s', e)
                        return user32.CallNextHookEx(
                            keyboard_hook_handle[0], code, message, lparam)

                    callback = callback_type(keyboard_hook_proc)
                    handle = user32.SetWindowsHookExW(
                        WH_KEYBOARD_LL, callback,
                        kernel32.GetModuleHandleW(None), 0)
                    if not handle:
                        raise ctypes.WinError()
                    keyboard_hook_callback[0] = callback
                    keyboard_hook_handle[0] = handle
                    logger.info('[RemoteControl] Windows 全局键盘钩子已启用')
                except Exception as e:
                    logger.warning('[RemoteControl] Windows 全局键盘钩子不可用：%s', e)

            def uninstall_keyboard_hook():
                handle = keyboard_hook_handle[0]
                if handle is None:
                    return
                try:
                    import ctypes
                    ctypes.windll.user32.UnhookWindowsHookEx(handle)
                except Exception as e:
                    logger.debug('[RemoteControl] 卸载全局键盘钩子失败：%s', e)
                finally:
                    keyboard_hook_handle[0] = None
                    keyboard_hook_callback[0] = None

            label.bind('<Motion>', mouse_move)
            label.bind('<ButtonPress-1>',
                       lambda e: mouse_event('leftdown', e))
            label.bind('<ButtonRelease-1>',
                       lambda e: mouse_event('leftup', e))
            label.bind('<ButtonPress-2>',
                       lambda e: mouse_event('middledown', e))
            label.bind('<ButtonRelease-2>',
                       lambda e: mouse_event('middleup', e))
            label.bind('<ButtonPress-3>',
                       lambda e: mouse_event('rightdown', e))
            label.bind('<ButtonRelease-3>',
                       lambda e: mouse_event('rightup', e))
            label.bind('<MouseWheel>', mouse_wheel)
            root.bind_all('<KeyPress>', lambda e: key_event(e, False))
            root.bind_all('<KeyRelease>', lambda e: key_event(e, True))
            root.update_idletasks()
            root.update()
            threading.Thread(
                target=read_decoded_frames,
                name=f'view-decode-{self.base_name}', daemon=True,
            ).start()
            waiting_since = time.monotonic()
            warned = False
            base_frame = None
            displayed_cursor_version = -1
            while (not self.stop_event.is_set() and not closed.is_set()
                   and player is self.player):
                try:
                    raw_frame = frames.get_nowait()
                except queue.Empty:
                    raw_frame = None
                if raw_frame is not None:
                    base_frame = Image.frombytes('RGB', (width, height), raw_frame)
                    waiting_since = time.monotonic()
                current_control_state = control_active()
                predicted_cursor_active = (
                    current_control_state and self.local_cursor is not None
                    and time.monotonic() - self.last_local_cursor_at < 0.18
                )
                cursor_version = (self.remote_cursor_version,
                                  self.local_cursor_version,
                                  predicted_cursor_active)
                if (base_frame is not None
                        and (raw_frame is not None
                             or cursor_version != displayed_cursor_version)):
                    frame = base_frame.copy()
                    cursor = (self.local_cursor if predicted_cursor_active
                              else self.remote_cursor)
                    if cursor is not None:
                        cursor_x = min(max(cursor[0], 0), width - 1)
                        cursor_y = min(max(cursor[1], 0), height - 1)
                        arm = max(8, min(width, height) // 60)
                        draw = ImageDraw.Draw(frame)
                        lines = [
                            (cursor_x - arm, cursor_y, cursor_x + arm, cursor_y),
                            (cursor_x, cursor_y - arm, cursor_x, cursor_y + arm),
                        ]
                        for line in lines:
                            draw.line(line, fill='black', width=5)
                            draw.line(line, fill='white', width=2)
                    screen_w = max(320, root.winfo_screenwidth() - 80)
                    screen_h = max(240, root.winfo_screenheight() - 120)
                    resampling = getattr(Image, 'Resampling', Image)
                    frame.thumbnail((screen_w, screen_h), resampling.LANCZOS)
                    displayed_image_size[0] = frame.size
                    photo = ImageTk.PhotoImage(frame)
                    label.configure(image=photo, text='', width=0, height=0)
                    label.image = photo
                    displayed_cursor_version = cursor_version
                elif (not warned and time.monotonic() - waiting_since >= 5):
                    warned = True
                    logger.warning('[RemoteView] FFmpeg 5 秒内未输出画面，窗口将继续等待；请查看随后 FFmpeg 日志')
                if current_control_state != last_control_state[0]:
                    title = ('远程控制' if current_control_state else '学生屏幕')
                    root.title(f'{title} {self.sip}')
                    if current_control_state:
                        install_keyboard_hook()
                        root.after_idle(focus_control_window)
                    else:
                        uninstall_keyboard_hook()
                    last_control_state[0] = current_control_state
                root.update_idletasks()
                root.update()
                if reader_done.is_set() and frames.empty():
                    label.configure(text='视频解码器已停止，请查看日志', image='',
                                    width=60, height=20)
                time.sleep(0.015)
        except Exception as e:
            if not self.stop_event.is_set():
                logger.warning('[RemoteView] Pillow/Tkinter 显示线程退出：%s', e)
        finally:
            try:
                uninstall_keyboard_hook()
            except UnboundLocalError:
                pass
            if closed.is_set():
                self.player_unavailable = True
                with remote_state_lock:
                    control_was_active = self.sip in remote_controls
                if control_was_active:
                    try:
                        stop_remote_control(self.sip)
                    except OSError as e:
                        logger.warning('[RemoteControl] 关闭窗口时停止远控失败：%s', e)
            if player is self.player:
                try:
                    player.terminate()
                except OSError:
                    pass
            if root is not None:
                try:
                    root.destroy()
                except Exception:
                    pass

    def _opencv_h264_reader(self, player, width, height):
        frame_size = width * height * 3
        window_name = f'学生屏幕 {self.sip}'
        try:
            import cv2
            import numpy as np
            while not self.stop_event.is_set() and player is self.player:
                chunks = bytearray()
                while len(chunks) < frame_size:
                    chunk = player.stdout.read(frame_size - len(chunks))
                    if not chunk:
                        return
                    chunks.extend(chunk)
                frame = np.frombuffer(chunks, dtype=np.uint8).reshape(
                    (height, width, 3)
                )
                cv2.imshow(window_name, frame)
                cv2.waitKey(1)
        except Exception as e:
            if not self.stop_event.is_set():
                logger.warning('[RemoteView] H264 显示线程退出：%s', e)
        finally:
            try:
                cv2.destroyWindow(window_name)
            except Exception:
                pass

    def _stop_player(self):
        player, self.player = self.player, None
        self.player_format = None
        kind, self.player_kind = self.player_kind, None
        self.player_size = None
        if player is None:
            return
        if kind == 'opencv-jpeg':
            try:
                import cv2
                cv2.destroyWindow(f'学生屏幕 {self.sip}')
            except Exception:
                pass
            return
        try:
            if player.stdin:
                player.stdin.close()
        except OSError:
            pass
        try:
            player.terminate()
        except OSError:
            pass


def probe_remote_view(sip, port=TCP_COMM_PORT, timeout=1.5):
    """仅探测学生端 TCP 服务是否监听；不发送 feature 8 或 SHCO。"""
    socket.inet_aton(sip)
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.settimeout(timeout)
    try:
        probe.bind((ip, 0))
        error = probe.connect_ex((sip, port))
        if error == 0:
            return True, None
        return False, f'TCP connect_ex={error}'
    except OSError as e:
        return False, str(e)
    finally:
        probe.close()


def start_remote_view(sip, port=TCP_COMM_PORT):
    if not _check_student(sip, 'view <学生IP> [TCP端口]'):
        return False
    with remote_state_lock:
        failure_time = remote_view_failures.get(sip)
        if failure_time is not None:
            remaining = VIEW_FAILURE_COOLDOWN - (time.monotonic() - failure_time)
            if remaining > 0:
                print(f'[观看] {sip} 仍在失败冷却中，请等待 {int(remaining) + 1} 秒；不要连续执行 view')
                return False
            remote_view_failures.pop(sip, None)
        if remote_views.get(sip):
            print(f'[观看] {sip} 已有观看会话；如需重启请先执行 view_stop {sip}')
            return False
    reachable, detail = probe_remote_view(sip, port)
    if not reachable:
        print(f'[观看] 未启动：{sip}:{port} 未监听（{detail}）。请先确认学生端已重新登录，再执行 view_probe')
        return False
    with remote_state_lock:
        session = RemoteViewSession(sip, port)
        remote_views[sip] = session
    try:
        send_remote_view_feature(sip, True)
    except Exception:
        with remote_state_lock:
            if remote_views.get(sip) is session:
                remote_views.pop(sip, None)
            remote_view_failures[sip] = time.monotonic()
        session.stop()
        raise
    session.start()
    return True


def stop_remote_view(sip, notify=True):
    with remote_state_lock:
        session = remote_views.pop(sip, None)
    if session:
        session.stop()
    if notify:
        send_remote_view_feature(sip, False)
    logger.info('[RemoteView] stop -> %s（本地会话=%s）', sip, bool(session))


def build_remote_control_payload(sip, mode, port):
    """构造 MCMD；mode 0/2 开始远控，mode 1 停止。"""
    payload = bytearray(53)
    struct.pack_into('<III', payload, 0, 53, 8, 0)
    payload[12:16] = b'MCMD'
    struct.pack_into('<I', payload, 16, mode)
    payload[20:24] = socket.inet_aton(sip)
    struct.pack_into('<H', payload, 24, port)
    return bytes(payload)


def choose_remote_control_port():
    """选择学生端模拟输入线程的 UDP 监听端口。"""
    if CONTROL_PORT:
        return CONTROL_PORT
    return random.SystemRandom().randint(49152, 65535)


def start_remote_control(sip, port=None):
    if not REMOTE_CONTROL_ENABLED:
        print('[远控] 已禁用；删除 TEACHER_ENABLE_REMOTE_CONTROL=0 后重启脚本即可启用')
        return False
    if not _check_student(sip, 'control <学生IP> [UDP端口]'):
        return False
    with remote_state_lock:
        session = remote_views.get(sip)
    if session is None or not session.connected_event.is_set():
        print('[远控] 未发送 MCMD：屏幕 TCP 通道尚未连接')
        return False
    if port is None:
        port = choose_remote_control_port()
    if not 1 <= port <= 0xFFFF:
        raise ValueError('远控 UDP 端口必须在 1..65535')
    # mode 0 和 2 都会在学生端调用 BeginSimulate；mode 2 还会先执行
    # 官方 control 分支的输入 Hook 初始化和本地输入锁定。
    mode = CONTROL_MODE
    if mode == 1:
        raise ValueError('TEACHER_CONTROL_MODE=1 是仅观看模式，不能用于 control')
    packet = build_command_transaction(
        build_remote_control_payload(sip, mode, port))
    sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sender.bind((ip, 0))
    with remote_state_lock:
        old = remote_controls.pop(sip, None)
        if old:
            old['sock'].close()
        remote_controls[sip] = {
            'port': port,
            'sock': sender,
            'input_count': 0,
            'ready_at': time.monotonic() + 0.35,
        }
    sock.sendto(packet, (sip, PORT))
    mode_name = 'Share' if mode == 0 else 'Control Student'
    logger.info('[RemoteControl] COMD/MCMD mode=%d (%s) -> %s:%d，输入端点=%s:%d',
                mode, mode_name, sip, PORT, sip, port)
    return port


def stop_remote_control(sip, notify=True):
    with remote_state_lock:
        state = remote_controls.pop(sip, None)
    port = state['port'] if state else (CONTROL_PORT or 0)
    if state:
        state['sock'].close()
    if notify:
        packet = build_command_transaction(
            build_remote_control_payload(sip, 1, port))
        sock.sendto(packet, (sip, PORT))
    logger.info('[RemoteControl] stop -> %s:%d', sip, port)


def send_remote_input(sip, kind, payload):
    if len(payload) != 20:
        raise ValueError('远控输入 payload 必须是 20 字节')
    with remote_state_lock:
        state = remote_controls.get(sip)
    if not state:
        print(f'[远控] {sip} 尚未 control，请先执行 control {sip}')
        return False
    startup_delay = state['ready_at'] - time.monotonic()
    if startup_delay > 0:
        time.sleep(startup_delay)
    packet = struct.pack('<II', 0x2321347C, kind) + payload
    state['sock'].sendto(packet, (sip, state['port']))
    with remote_state_lock:
        state['input_count'] += 1
        input_count = state['input_count']
    if kind == 16 or input_count <= 8 or input_count % 100 == 0:
        logger.info('[RemoteControl] input #%d kind=%d -> %s:%d data=%s',
                    input_count, kind, sip, state['port'], packet.hex(' '))
    else:
        logger.debug('[RemoteControl] input #%d kind=%d -> %s:%d\n%s',
                     input_count, kind, sip, state['port'], hexdump(packet))
    return True


MOUSE_MESSAGES = {
    'move': 0x0200,
    'leftdown': 0x0201,
    'leftup': 0x0202,
    'rightdown': 0x0204,
    'rightup': 0x0205,
    'middledown': 0x0207,
    'middleup': 0x0208,
    'wheel': 0x020A,
}


def send_remote_mouse(sip, action, x, y, data=0, swapped=0):
    action = action.lower()
    if action not in MOUSE_MESSAGES:
        raise ValueError('鼠标动作应为 ' + '/'.join(MOUSE_MESSAGES))
    if not 0 <= x <= 65535 or not 0 <= y <= 65535:
        raise ValueError('鼠标坐标必须在 0..65535')
    payload = struct.pack('<IIIII', MOUSE_MESSAGES[action], x, y,
                          data & 0xFFFFFFFF, swapped & 0xFFFFFFFF)
    sent = send_remote_input(sip, 1, payload)
    if sent and action != 'move':
        logger.info('[RemoteControl] mouse %s -> %s (%d,%d) data=%d',
                    action, sip, x, y, data)
    return sent


def send_remote_key(sip, virtual_key, key_up=False, scan_code=None,
                    extended=False):
    if not 0 <= virtual_key <= 0xFFFF:
        raise ValueError('虚拟键码必须在 0..0xFFFF')
    if scan_code is None:
        try:
            import ctypes
            scan_code = ctypes.windll.user32.MapVirtualKeyW(virtual_key, 0)
        except Exception:
            scan_code = virtual_key
    flags = (1 if extended else 0) | (0x80 if key_up else 0)
    payload = struct.pack('<HHI', scan_code & 0xFFFF,
                          virtual_key & 0xFFFF, flags) + b'\x00' * 12
    return send_remote_input(sip, 16, payload)


def send_chat(sip, text):
    """向已登录学生发送聊天消息（MESS，payload type=0x800）。"""
    if sip not in students:
        print(f'[命令] 学生 {sip} 未登录')
        return
    try:
        text_utf16 = text.encode('utf-16-le') + b'\x00\x00'
        # [12..15] 经测试应设为 UTF-16 码元数（含结尾空字符），否则学生端可能只显示第一个字。
        wchar_count = len(text_utf16) // 2
        payload = (struct.pack('<I', 16 + len(text_utf16))
                   + struct.pack('<I', 0x800)
                   + struct.pack('<I', 0)
                   + struct.pack('<I', wchar_count)
                   + text_utf16)
        mess = (struct.pack('<II', 0x5353454D, 1)
                + struct.pack('<I', 1)
                + socket.inet_aton(sip)
                + payload)
        sock2.sendto(mess, (sip, SPORT))
        logger.info('[命令] 发送聊天消息 -> %s: %s', sip, text)
        print(f'[命令] 聊天消息已发送给 {sip}')
    except Exception as e:
        logger.error('[命令] 发送聊天消息失败：%s', e, exc_info=True)
        print(f'[命令] 发送失败：{e}')


def request_info(sip, rtype=0):
    """请求学生上报信息（MESS，payload type=0x100000）。

    rtype（学生端 sub_445670 的分支条件）：
           0=全部（type 5 系统信息 + type 6 窗口列表 + type 7 进程列表）
           1=type 6 窗口/应用程序列表（hwnd+标题，分片）
           2=type 7 进程列表（pid+exe名，分片）
    学生端入口: sub_44CA70 [payload+4]==0x100000 → sub_445670。
    """
    if sip not in students:
        print(f'[命令] 学生 {sip} 未登录')
        return
    try:
        payload = (struct.pack('<I', 16)
                   + struct.pack('<I', 0x100000)
                   + struct.pack('<I', 0)
                   + struct.pack('<I', rtype))
        mess = (struct.pack('<II', 0x5353454D, 1)
                + struct.pack('<I', 1)
                + socket.inet_aton(sip)
                + payload)
        sock2.sendto(mess, (sip, SPORT))
        logger.info('[Info] 信息请求 rtype=%d -> %s:%d', rtype, sip, SPORT)
    except Exception as e:
        logger.error('[Info] 发送信息请求失败：%s', e, exc_info=True)
        print(f'[命令] 发送失败：{e}')


def send_kill(sip, pid=None, hwnd=None, force=1):
    """结束进程 / 结束应用程序（MESS，0x100000 通道，学生端 sub_445670 type 4/3）。

    pid  → type 4（按进程结束）；hwnd → type 3（按窗口结束应用程序）。
    force=1: TerminateProcess 强杀；force=0: 先给主窗口发 WM_CLOSE（温和结束）。
    学生端 fire-and-forget 无确认包；杀完重新 info 刷新列表验证结果。
    """
    if sip not in students:
        print(f'[命令] 学生 {sip} 未登录')
        return
    if pid is None and hwnd is None:
        print('[命令] 需要 pid 或 hwnd')
        return
    rtype = 4 if pid is not None else 3
    payload = (struct.pack('<I', 24) + struct.pack('<I', 0x100000)
               + struct.pack('<I', 0) + struct.pack('<I', rtype)
               + struct.pack('<I', hwnd or 0) + struct.pack('<I', pid or 0)
               + struct.pack('<I', force))
    mess = (struct.pack('<II', 0x5353454D, 1) + struct.pack('<I', 1)
            + socket.inet_aton(sip) + payload)
    kind = f'进程 pid={pid}' if rtype == 4 else f'应用窗口 hwnd=0x{hwnd:08X}'
    try:
        sock2.sendto(mess, (sip, SPORT))
        logger.info('[命令] 结束%s -> %s, force=%d', kind, sip, force)
        print(f'[命令] 已向 {sip} 发送结束{kind}(force={force})')
    except Exception as e:
        logger.error('[命令] 发送结束命令失败：%s', e, exc_info=True)
        print(f'[命令] 发送失败：{e}')


def send_open_url(sip, url):
    """打开网页/文件（COMD 应用命令，cmdId 0x18，sub_44A490 case 0x18）。

    学生端执行 ShellExecuteW(0, "open", url, ...)：网址走默认浏览器；
    也可以传学生机上的文件路径，按扩展名关联程序打开（.txt/.jpg 等）。
    """
    if sip not in students:
        print(f'[命令] 学生 {sip} 未登录')
        return
    payload = (struct.pack('<I', 0x200) + struct.pack('<I', 0)
               + struct.pack('<I', 0x18) + struct.pack('<I', 0)
               + url.encode('utf-16-le') + b'\x00\x00'
               + b'\x00' * 4)
    pkt = build_comd_command_ex(0x80000010, payload,
                                'f96a6d195b2946b9ab958a143ecddc26')
    try:
        sock.sendto(pkt, (sip, PORT))
        logger.info('[命令] 打开网页/文件 -> %s: %s', sip, url)
        print(f'[命令] 已向 {sip} 发送打开命令：{url}')
    except Exception as e:
        logger.error('[命令] 发送打开命令失败：%s', e, exc_info=True)
        print(f'[命令] 发送失败：{e}')


def send_run_program(sip, path, args='', show=0, fallback=1):
    """远程运行程序（COMD 应用命令，cmdId 0x0F，case 0x0F → sub_432CB0）。

    学生端执行 CreateProcessW("\"path\" args")（服务态用 CreateProcessAsUser）。
    path 必须是学生机上的绝对路径；show: 0=正常 1=最小化 2=最大化；
    fallback=1 时启动失败会在系统目录查找同名程序重试一次。
    """
    if sip not in students:
        print(f'[命令] 学生 {sip} 未登录')
        return
    body = struct.pack('<I', 0x0F) + struct.pack('<I', fallback)
    body += path.encode('utf-16-le')[:510].ljust(512, b'\x00')   # a2+8  路径 256 wchar
    body += args.encode('utf-16-le')[:318].ljust(320, b'\x00')   # a2+520 参数 160 wchar
    body += struct.pack('<I', show)                                 # a2+840 窗口模式
    payload = (struct.pack('<I', 0x200) + struct.pack('<I', 0)
               + body + b'\x00' * 4)
    pkt = build_comd_command_ex(0x80000010, payload,
                                'f96a6d195b2946b9ab958a143ecddc26')
    try:
        sock.sendto(pkt, (sip, PORT))
        logger.info('[命令] 远程运行 -> %s: "%s" %s (show=%d)', sip, path, args, show)
        print(f'[命令] 已向 {sip} 发送运行命令："{path}" {args}')
    except Exception as e:
        logger.error('[命令] 发送运行命令失败：%s', e, exc_info=True)
        print(f'[命令] 发送失败：{e}')


def _parse_id_name_pairs(buf):
    """解析 {u32 id, wchar name\0} 序列（type 6 窗口列表 / type 7 进程列表的条目）。

    学生端条目格式（sub_445670）：id(4) + name(UTF-16LE) + \\x00\\x00，
    每条 6 + 2*len(name) 字节。返回 [(id, name), ...]，容错截断。
    """
    entries = []
    pos, end = 0, len(buf)
    while pos + 6 <= end:
        rid = struct.unpack('<I', buf[pos:pos + 4])[0]
        chars = bytearray()
        p = pos + 4
        while p + 2 <= end and buf[p:p + 2] != b'\x00\x00':
            chars += buf[p:p + 2]
            p += 2
        name = bytes(chars).decode('utf-16-le', errors='ignore')
        entries.append((rid, name))
        pos = p + 2
    return entries


def _parse_student_info(payload, sip):
    """解析 type 5 学生信息结构体（自 payload 起，含 12 字节消息头）。

    布局（学生端 sub_445670 填充，均为 UTF-16LE 定长字段）：
      +0x0C  DWORD 5            +0x10  计算机名[32]   +0x50  学生ID u32
      +0x54  MAC[6]             +0x5A  登录用户[32]   +0x9A  OS名称[32]
      +0xDA  OS版本[64]         +0x21A CPU厂商[32]   +0x25A CPU型号[64]
      +0x2DA 内存 "xxxx MB"[16]
    """
    def wstr(off, maxlen):
        raw = payload[off:off + maxlen * 2]
        return raw.decode('utf-16-le', errors='ignore').split('\x00')[0]

    info = {
        'name': wstr(0x10, 32),
        'stu_id': struct.unpack('<I', payload[0x50:0x54])[0],
        'mac': '-'.join(f'{b:02X}' for b in payload[0x54:0x5A]),
        'user': wstr(0x5A, 32),
        'os': wstr(0x9A, 32),
        'osver': wstr(0xDA, 64),
        'cpu_vendor': wstr(0x21A, 32),
        'cpu_model': wstr(0x25A, 64),
        'mem': wstr(0x2DA, 16),
    }
    if sip in students:
        students[sip]['info'] = info
    return info


def build_comd_command(cmd_code, payload):
    """构造 COMD 命令包（Magic=0x434F4D44，即代码中的 DMOC）。"""
    global cmd_seq
    cmd_id = cmd_seq
    cmd_seq += 1
    inner = (struct.pack('<I', cmd_code)
             + struct.pack('<I', cmd_id)
             + struct.pack('<I', len(payload))
             + struct.pack('<I', 0)      # reserved
             + payload)
    return (struct.pack('<II', 0x434F4D44, 0x10000)
            + struct.pack('<I', len(inner))
            + bytes.fromhex('ce90fd383df5844c857fa35183c051f3')
            + inner)


def build_comd_command_ex(cmd_code, payload, guid_hex, extra_header=b''):
    """构造 COMD 命令包，可自定义 GUID 与 GUID 后的额外头。"""
    global cmd_seq
    cmd_id = cmd_seq
    cmd_seq += 1
    inner = (struct.pack('<I', cmd_code)
             + struct.pack('<I', cmd_id)
             + struct.pack('<I', len(payload))
             + struct.pack('<I', 0)
             + payload)
    return (struct.pack('<II', 0x434F4D44, 0x10000)
            + struct.pack('<I', len(extra_header) + len(inner))
            + bytes.fromhex(guid_hex)
            + extra_header
            + inner)


def build_blackscreen_mess_payload(lock_input=True, timeout=10, text=None, text_color=0x0000FFFF):
    """构造黑屏安静命令的 MESS payload。

    逐字节匹配真实抓包（教师端 sub_54C4E0，MESS type=0x20）。

    抓包验证结构（教师到当前频道对应的会话组播端点）：
      [0..3]  = 总长度 (基础 39 字节 + 可选文本)
      [4..7]  = 0x20 (黑屏)
      [8..11] = 0x80000000 (启动标志)
      [12..15]= lock_input (1=锁定键鼠)
      [16..19]= 0x01 (禁用学生端本地定时器，由教师端负责超时解锁)
      [20..23]= timeout (超时秒数, 0=永久；供协议字段保持一致)
      [24..27]= has_text (0/1)
      [28..31]= text_color (Windows COLORREF: 0x00BBGGRR)
      [32..35]= 0x00000000 (field_5)
      [36..38]= 0xA00520 (padding, 仅 has_text=0 时)
      [36..]  = UTF-16LE 文本 (has_text=1 时)

    text_color 默认值 0x0000FFFF = 黄色 (R=255,G=255,B=0)，匹配真实教师端。
    要白色用 0x00FFFFFF，红色用 0x000000FF。
    """
    has_text = 1 if text else 0
    text_utf16 = b''
    if has_text:
        text_utf16 = (text.encode('utf-16-le') + b'\x00\x00') if text else b''

    total_len = 39 + len(text_utf16)  # 基础 39 字节

    payload = struct.pack('<I', total_len)               # [0] 总长
    payload += struct.pack('<I', 0x20)                    # [4] 黑屏
    payload += struct.pack('<I', 0x80000000)              # [8] 启动标志
    payload += struct.pack('<I', 1 if lock_input else 0)  # [12] 锁定输入
    payload += struct.pack('<I', 1)                       # [16] 不启用学生端本地定时器
    payload += struct.pack('<I', timeout)                 # [20] 超时
    payload += struct.pack('<I', has_text)                # [24] 有自定义文字
    payload += struct.pack('<I', text_color)              # [28] 文字颜色 (0x00BBGGRR)
    payload += struct.pack('<I', 0)                       # [32] field_5
    if has_text:
        payload += text_utf16                             # [36+] UTF-16LE 文本
    else:
        payload += b'\xa0\x05\x20'                        # [36..38] padding (来自真实抓包)
    return payload


# 跟踪各学生的自动解锁定时器，方便手动解锁时取消
blackscreen_timers = {}   # sip -> threading.Timer


def _send_comd_blackscreen_lock(sip, timeout=10):
    """补发 COMD case 6 黑屏锁定命令，兼容只处理该路径的学生端。

    学生端反编译确认：case 6 的 lock_input=0 仅表示“不新加锁”，并
    不是解锁命令。这里因此只发送 lock_input=1。timer_flag=1 禁用
    学生端本地定时器，统一由 blackscreen_timers 负责超时解锁，避免
    永久黑屏被 COMD 中固定的 10 秒定时器提前解除。
    """
    payload = struct.pack('<I', 0x200)        # subcmd
    payload += struct.pack('<I', 0)            # flags
    payload += struct.pack('<I', 6)            # case 6 = 黑屏/锁键鼠
    payload += struct.pack('<I', 1)            # lock_input=1
    payload += struct.pack('<I', 1)            # 禁用学生端本地定时器
    payload += struct.pack('<I', timeout)       # 与 MESS timeout 保持一致
    payload += struct.pack('<I', 0)            # has_text
    payload += b'\x00' * 8                    # padding
    pkt = build_comd_command_ex(0x80000010, payload, 'f96a6d195b2946b9ab958a143ecddc26')
    sock.sendto(pkt, (sip, PORT))
    logger.info('[锁键鼠] COMD case6 lock=1 timer_flag=1 timeout=%d -> %s:%d',
                timeout, sip, PORT)


def send_blackscreen(sip, lock_input=True, timeout=10, text=None):
    """向已登录学生发送黑屏安静命令。

    MESS 协议 → 当前频道对应的会话组播端点（黑屏窗口、bit 0x20 状态，
                  lock_input 非零时也会直接锁定键鼠）
    COMD 协议 → 学生单播 :4705（锁定兼容补包，sub_44A490 case 6）

    超时由教师端主动发解锁包实现——先发 flags=0x80000000（锁），
    时间到再发 flags=0x90000000（解）。
    """
    if sip not in students:
        print(f'[命令] 学生 {sip} 未登录')
        return
    try:
        # 1) MESS 黑屏包 → 组播（创建窗口、设置 bit 0x20，并按 lock_input 锁键鼠）
        payload = build_blackscreen_mess_payload(lock_input, timeout, text)
        mess = (struct.pack('<II', 0x5353454D, 1)
                + struct.pack('<I', 1)
                + socket.inet_aton(sip)
                + payload)
        sock2.sendto(mess, (SMCAST, SPORT))

        # 2) COMD case 6 → 单播兼容补包；不启用学生端本地定时器
        if lock_input:
            _send_comd_blackscreen_lock(sip, timeout=timeout)

        # 取消之前的定时器
        if sip in blackscreen_timers:
            blackscreen_timers[sip].cancel()
            del blackscreen_timers[sip]

        if timeout > 0:
            timeout_str = f'{timeout}秒后自动解锁'
            t = threading.Timer(timeout, _auto_unlock, args=(sip,))
            t.daemon = True
            t.start()
            blackscreen_timers[sip] = t
        else:
            timeout_str = '永久（需手动 unlock）'

        logger.info('[命令] 黑屏安静 -> %s, lock=%s, timeout=%s, text=%s',
                    sip, lock_input, timeout_str, text)
        print(f'[命令] 已向 {sip} 发送黑屏安静（{timeout_str}）')
    except Exception as e:
        logger.error('[命令] 发送黑屏安静失败：%s', e, exc_info=True)
        print(f'[命令] 发送失败：{e}')


def _auto_unlock(sip):
    """定时器回调：到了超时时间自动解锁。"""
    if sip in blackscreen_timers:
        del blackscreen_timers[sip]
    if sip in students:
        logger.info('[AutoUnlock] 超时自动解锁 %s', sip)
        print(f'[自动] {sip} 黑屏超时，正在解锁...')
        _do_unlock(sip)
    else:
        logger.info('[AutoUnlock] %s 已下线，跳过', sip)


def _do_unlock(sip):
    """通过 MESS 停止标志关闭黑屏并解除键鼠锁。"""
    try:
        # MESS 解锁 → 组播（flags=0x90000000，清除 bit 0x20）
        payload = (struct.pack('<I', 0x0D)
                   + struct.pack('<I', 0x20)
                   + struct.pack('<I', 0x90000000)
                   + b'\x01')
        mess = (struct.pack('<II', 0x5353454D, 1)
                + struct.pack('<I', 1)
                + socket.inet_aton(sip)
                + payload)
        sock2.sendto(mess, (SMCAST, SPORT))
        logger.info('[解锁] MESS -> %s:%d 目标=%s', SMCAST, SPORT, sip)
    except Exception as e:
        logger.error('[解锁] 发送失败：%s', e, exc_info=True)


def send_unlock(sip):
    """向已登录学生发送 MESS 黑屏停止/解锁命令。"""
    if sip not in students:
        print(f'[命令] 学生 {sip} 未登录')
        return
    # 取消自动解锁定时器
    if sip in blackscreen_timers:
        blackscreen_timers[sip].cancel()
        del blackscreen_timers[sip]
    _do_unlock(sip)
    print(f'[命令] 已向 {sip} 发送解锁')


def send_shutdown(sip, reboot=False, delay=0, force=True, text=None):
    """关机/重启学生机（COMD 0x80000010，category=0x200 → sub_44A490）。

    cmdId: 0x14=关机，0x13=重启，|0x10000000=强制（跳过学生端倒计时气泡）。
    delay>0 且非 force 时，学生端弹倒计时气泡（(delay+1)*1000ms，文本取 text）。
    执行端为学生端目录下 Shutdown.exe：关机=-nb，重启=-b，force=-f/-nf，
    执行后学生端进程自杀退出。

    注意：payload 末尾必须多补 4 字节——学生端按包内 len 从 body+0xC 复制，
    会从 reserved 字段开始算，吃掉 payload 尾部 4 字节。
    """
    if sip not in students:
        print(f'[命令] 学生 {sip} 未登录')
        return
    cmd = (0x13 if reboot else 0x14) | (0x10000000 if force else 0)
    payload = struct.pack('<I', 0x200)                # category: 应用命令
    payload += struct.pack('<I', 0)                   # flags
    payload += struct.pack('<I', cmd)                 # cmdId
    payload += struct.pack('<I', delay)               # 延迟秒数
    payload += b'\x00' * 8                            # reserved
    if text:
        payload += text.encode('utf-16-le') + b'\x00\x00'
    payload += b'\x00' * 4                            # 吸收接收端 len 截断
    pkt = build_comd_command_ex(0x80000010, payload,
                                'f96a6d195b2946b9ab958a143ecddc26')
    action = '重启' if reboot else '关机'
    try:
        sock.sendto(pkt, (sip, PORT))
        mode = '强制立即' if force else (f'倒计时{delay}秒' if delay > 0 else '立即')
        logger.info('[命令] %s -> %s, cmd=0x%08X, delay=%d, text=%s',
                    action, sip, cmd, delay, text)
        print(f'[命令] 已向 {sip} 发送{mode}{action}')
    except Exception as e:
        logger.error('[命令] 发送%s失败：%s', action, e, exc_info=True)
        print(f'[命令] 发送失败：{e}')




def build_dmoc():
    """构造 DMOC 包（教师端控制信息）。"""
    cg = bytes.fromhex('ce90fd383df5844c857fa35183c051f3')
    dd = b'\x20\x4e\x00\x00' + socket.inet_aton(ip) + b'\x35\x00\x00\x00\x35\x00\x00\x00\x00\x00\x00\x01\x00\x00\x00\x80'
    dd += bytes.fromhex('e10202331e16e102023421160000a046000020419a99993fa0052000')
    dd += b'\x01\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x3d\x00'
    return struct.pack('<II', 0x434F4D44, 0x10000) + struct.pack('<I', len(dd)) + cg + dd


def build_lpnt(policy_version=3, enabled=True, width=80, height=60, refresh_seconds=5):
    """构造缩略图策略包：版本、启用标志、宽、高、刷新秒数。"""
    lg = bytes.fromhex('aa3a8dbe2b906645908ea29526218540')
    policy = struct.pack('<IIIII', policy_version, int(enabled),
                         width, height, refresh_seconds)
    return struct.pack('<III', 0x544E504C, 0x10000, len(policy)) + lg + policy


def build_srnt(frame_seq, complete=True, missing_parts=()):
    """构造学生端实际接收的 SRNT 帧确认/重传请求。"""
    lg = bytes.fromhex('aa3a8dbe2b906645908ea29526218540')
    if missing_parts is None:
        payload = struct.pack('<III', frame_seq, 0, 0xFFFFFFFF)
    else:
        missing_parts = tuple(missing_parts)
        payload = struct.pack('<III', frame_seq, int(complete), len(missing_parts))
        if missing_parts:
            payload += struct.pack(f'<{len(missing_parts)}H', *missing_parts)
    # DLL 要求 payload 至少 14 字节；最后两个字节不参与解析。
    payload += b'\x00\x00'
    return struct.pack('<III', 0x544E5253, 0x10000, len(payload)) + lg + payload


def keep_alive_preview(sip):
    """学生登录后周期性发送启用的 LPNT + DMOC，直到开始收到预览。"""
    lp = build_lpnt(3, True)
    dm = build_dmoc()
    logger.info('[KeepAlive] 启动 %s', sip)
    while running and sip in students:
        if sip in previews:
            logger.info('[KeepAlive] %s previews 已存在，停止', sip)
            break
        try:
            sock.sendto(lp, (sip, PORT))
            logger.debug('[KeepAlive] LPNT -> %s', sip)
        except Exception as e:
            logger.error('[KeepAlive] LPNT -> %s 失败：%s', sip, e, exc_info=True)
        time.sleep(0.05)
        try:
            sock.sendto(dm, (sip, PORT))
            logger.debug('[KeepAlive] DMOC -> %s', sip)
        except Exception as e:
            logger.error('[KeepAlive] DMOC -> %s 失败：%s', sip, e, exc_info=True)
        time.sleep(0.5)
    logger.info('[KeepAlive] %s 退出', sip)


def handle_tnal(d, sip):
    """接收 LANT 预览缩略图片段并拼成 JPEG。"""
    logger.debug('[LANT] RECV from %s, len=%d\n%s', sip, len(d), hexdump(d[:256]))

    if len(d) < 48:
        logger.warning('[TNAL] 包太短：%d 字节 from %s', len(d), sip)
        return

    try:
        frame_seq = struct.unpack('<I', d[32:36])[0]
        total = struct.unpack('<I', d[36:40])[0]
        offset = struct.unpack('<I', d[40:44])[0]
        frag_len = struct.unpack('<I', d[44:48])[0]
    except struct.error as e:
        logger.error('[TNAL] 解包失败 from %s：%s', sip, e, exc_info=True)
        return

    frag = d[48:48+frag_len]
    logger.debug('[LANT] %s frame=%d total=%d offset=%d frag_len=%d',
                 sip, frame_seq, total, offset, frag_len)

    if not frag or total == 0 or offset >= total:
        logger.warning('[LANT] 非法片段 frame=%d total=%d offset=%d from %s',
                       frame_seq, total, offset, sip)
        return

    state = previews.get(sip)
    if state is None or state['frame_seq'] != frame_seq or state['total'] != total:
        logger.info('[LANT] %s 新建帧 frame=%d total=%d', sip, frame_seq, total)
        state = {
            'frame_seq': frame_seq,
            'total': total,
            'buf': bytearray(total),
            'got': 0,
            'received': {},
        }
        previews[sip] = state

    end = min(offset + len(frag), total)
    written = end - offset
    if written <= 0:
        logger.warning('[LANT] 非法写入 offset=%d end=%d from %s', offset, end, sip)
        return

    state['buf'][offset:end] = frag[:written]
    previous = state['received'].get(offset, 0)
    state['received'][offset] = max(previous, written)
    state['got'] += max(0, written - previous)
    logger.debug('[LANT] %s frame=%d 进度 %d/%d (+%d)',
                 sip, frame_seq, state['got'], total, max(0, written - previous))

    if state['got'] >= total:
        idx = 0
        while True:
            fn = os.path.join(LOG_DIR, f'preview_{sip.replace(".", "_")}_{idx}.jpg')
            if not os.path.exists(fn):
                break
            idx += 1
        try:
            with open(fn, 'wb') as f:
                f.write(state['buf'])
            logger.info('[Preview] 已保存原图 %s (%d bytes)', fn, total)
        except Exception as e:
            logger.error('[Preview] 保存原图 %s 失败：%s', fn, e, exc_info=True)
            return

        # 极域学生端 JPEG 是 bottom-up DIB + 仅色度反相（Cb/Cr 反相，Y 不变）。
        try:
            fixed_fn = fn.replace('.jpg', '_fixed.jpg')
            img = Image.open(io.BytesIO(state['buf']))
            if img.mode != 'RGB':
                img = img.convert('RGB')
            img = img.transpose(Image.FLIP_TOP_BOTTOM)
            ycbcr = img.convert('YCbCr')
            y, cb, cr = ycbcr.split()
            cb = ImageOps.invert(cb)
            cr = ImageOps.invert(cr)
            img = Image.merge('YCbCr', (y, cb, cr)).convert('RGB')
            img.save(fixed_fn, 'JPEG', quality=95)
            logger.info('[Preview] 已保存修复图 %s', fixed_fn)
        except Exception as e:
            logger.error('[Preview] 修复图保存失败：%s', e, exc_info=True)

        logger.info('[Preview] %s 接收完成', sip)
        completed_preview_frames[sip] = frame_seq
        del previews[sip]


def handle_mess(d, sip, sp, via='unknown'):
    """解析学生端发来的 MESS 消息包（聊天/提示类）。"""
    if len(d) < 12:
        logger.warning('[MESS] 包过短（%d 字节）from %s:%d via %s', len(d), sip, sp, via)
        return

    try:
        magic, sender_id, rcpt_count = struct.unpack('<III', d[:12])
        header_len = 12 + 4 * rcpt_count
        if len(d) < header_len:
            logger.warning('[MESS] 头长度不足 from %s:%d (rcpt_count=%d)', sip, sp, rcpt_count)
            return
        payload = d[header_len:]
    except struct.error as e:
        logger.error('[MESS] 解包失败 from %s:%d：%s', sip, sp, e)
        return

    logger.info('[MESS] RECV from %s:%d via %s, sender_id=0x%08X, rcpt_count=%d, payload_len=%d',
                sip, sp, via, sender_id, rcpt_count, len(payload))
    logger.debug('[MESS] payload hex\n%s', hexdump(payload[:256]))

    text = None
    msg_kind = 'unknown'
    # 去重键：区分消息类别/子类型，避免交替消息绕过相邻去重
    dedupe_key = None
    msg_type = struct.unpack('<I', payload[4:8])[0] if len(payload) >= 8 else 0
    category = struct.unpack('<I', payload[8:12])[0] if len(payload) >= 12 else 0
    subtype = struct.unpack('<I', payload[12:16])[0] if len(payload) >= 16 else 0

    # IDA 中聊天消息负载结构：
    # [0..3]=总长, [4..7]=0x800, [8..11]=0, [12..15]=1, [16..]=UTF-16-LE 字符串
    if len(payload) >= 16 and msg_type == 0x800:
        dedupe_key = 'chat'
        try:
            raw = payload[16:].rstrip(b'\x00')
            if len(raw) % 2:
                raw = raw[:-1]
            text = raw.decode('utf-16-le')
            msg_kind = 'chat'
        except Exception as e:
            logger.debug('[MESS] 聊天消息 UTF-16-LE 解码失败：%s', e)

    elif len(payload) >= 24 and msg_type == 0:
        dedupe_key = f'{category:#010x}/{subtype}'
        extra = struct.unpack('<I', payload[20:24])[0]
        if category == 0x800000:
            # 信息上报（request_info 0x100000 的回复）：
            # [12..15]: 5=系统信息 6=窗口列表(分片) 7=进程列表(分片)
            if subtype == 5:
                if len(payload) >= 0x2E0:
                    try:
                        info = _parse_student_info(payload, sip)
                        text = (f"[学生信息] 计算机名={info['name']} 用户={info['user']} "
                                f"MAC={info['mac']} OS={info['os']} {info['osver']} "
                                f"CPU={info['cpu_vendor']}/{info['cpu_model']} 内存={info['mem']}")
                        msg_kind = 'status'
                    except Exception as e:
                        logger.debug('[MESS] 学生信息解析失败：%s', e)
                else:
                    logger.debug('[MESS] type 5 学生信息长度不足: %d', len(payload))
            elif subtype in (6, 7):
                # [16..19]=分片标志(1=首片), [20..]={u32 id, wchar name\0} 序列
                # type 6=窗口/应用程序列表(hwnd+标题), type 7=进程列表(pid+exe名)
                chunk_flag = struct.unpack('<I', payload[16:20])[0]
                entries = _parse_id_name_pairs(payload[20:])
                store_key = 'windows' if subtype == 6 else 'processes'
                if sip in students:
                    if chunk_flag == 1 or store_key not in students[sip]:
                        students[sip][store_key] = []
                    # 按 (id, name) 去重，防止首片丢失导致的重复累积
                    existing = students[sip][store_key]
                    seen = set(existing)
                    for e in entries:
                        if e not in seen:
                            seen.add(e)
                            existing.append(e)
                total = len(students[sip][store_key]) if sip in students and store_key in students[sip] else len(entries)
                kind = '窗口' if subtype == 6 else '进程'
                names = '，'.join(n for _, n in entries[:6])
                text = (f'[{kind}列表{"首片" if chunk_flag == 1 else "续片"}] '
                        f'本片 {len(entries)} 个，累计 {total} 个：{names}'
                        + ('…' if len(entries) > 6 else ''))
                msg_kind = 'status'
                logger.debug('[MESS] %s列表完整分片: %s', kind,
                             '，'.join(f'{p}:{n}' for p, n in entries))
            else:
                logger.debug('[MESS] 未知信息上报子类型 %d', subtype)
        else:
            # 状态消息（category=3 等）：
            # [12..15]=子类型, [16..19]=字符串最大长度, [20..23]=PID/计数/额外数据, [24..]=UTF-16-LE 字符串
            if subtype == 6:
                try:
                    raw = payload[24:].rstrip(b'\x00')
                    if len(raw) % 2:
                        raw = raw[:-1]
                    title = raw.decode('utf-16-le')
                    text = f'[窗口标题] {title}'
                    msg_kind = 'status'
                except Exception as e:
                    logger.debug('[MESS] 窗口标题解码失败：%s', e)
            elif subtype == 7:
                # sub_43B080：调用 Wlanapi 获取可用 WiFi 网络数量，-1 表示检测失败
                count = extra if extra != 0xFFFFFFFF else -1
                text = f'[WiFi可用网络数量] {count}'
                msg_kind = 'status'
            elif subtype == 1:
                text = f'[IE/浏览器URL信息] extra=0x{extra:08X}'
                msg_kind = 'status'
            elif subtype == 0:
                text = f'[窗口标题清空/PID=0x{extra:08X}]'
                msg_kind = 'status'
            elif subtype == 3:
                text = '[系统性能/进程信息]'
                msg_kind = 'status'
            else:
                logger.debug('[MESS] 未知状态子类型 %d (category=%#x)', subtype, category)

    if text:
        if msg_kind == 'chat':
            logger.info('[MESS] 来自 %s:%d 的聊天消息：%s', sip, sp, text)
        elif last_status.get((sip, dedupe_key)) == text:
            # 内容无变化的同类消息（周期性窗口标题/WiFi/列表分片）只记 DEBUG
            logger.debug('[MESS] 来自 %s:%d 的状态消息(重复)：%s', sip, sp, text)
        else:
            last_status[(sip, dedupe_key)] = text
            logger.info('[MESS] 来自 %s:%d 的状态消息：%s', sip, sp, text)
    else:
        key = f'<未解析 type=0x{msg_type:08X} len={len(payload)}>'
        if last_status.get((sip, key)) == payload[:64]:
            logger.debug('[MESS] 来自 %s:%d 的消息无法解析文本(重复)', sip, sp)
        else:
            last_status[(sip, key)] = payload[:64]
            logger.info('[MESS] 来自 %s:%d 的消息无法解析文本，payload_len=%d, msg_type=0x%08X',
                        sip, sp, len(payload), msg_type)


def broadcast():
    logger.info('[Broadcast] 启动')
    first_cycle = True
    while running:
        try:
            oonc_packet = oonc()
            count = send_to_targets(sock, oonc_packet,
                                    MAIN_ANNOUNCE_TARGETS, 'OONC')
            logger.debug('[Broadcast] OONC 已发送到 %d 个目标', count)
        except Exception as e:
            logger.error('[Broadcast] OONC 失败：%s', e, exc_info=True)
            oonc_packet = b''
            count = 0
        time.sleep(0.5)

        try:
            normal_packet = nanc()
            auto_packet = canc()
            normal_count = send_to_targets(sock, normal_packet, MAIN_ANNOUNCE_TARGETS,
                                           'NANC')
            auto_count = send_to_targets(sock, auto_packet, MAIN_ANNOUNCE_TARGETS,
                                         'CANC')
            logger.debug('[Broadcast] NANC/CANC 已发送到 %d/%d 个目标',
                         normal_count, auto_count)
            if first_cycle:
                targets = ', '.join(f'{host}:{port}'
                                    for host, port in MAIN_ANNOUNCE_TARGETS)
                logger.info(
                    '[Broadcast] 首轮发送完成：OONC len=%d sent=%d；'
                    'NANC len=%d sent=%d；CANC len=%d mask=0x%08X sent=%d；'
                    'targets=%s',
                    len(oonc_packet), count, len(normal_packet), normal_count,
                    len(auto_packet), 1 << (CHANNEL_ID - 1), auto_count, targets)
                first_cycle = False
        except Exception as e:
            logger.error('[Broadcast] NANC/CANC 失败：%s', e, exc_info=True)
        time.sleep(0.5)
    logger.info('[Broadcast] 退出')


def session_anno():
    logger.info('[Session] 广播线程启动')
    first_cycle = True
    while running:
        try:
            pkt1 = struct.pack('<II', 0x4F4E4E41, 1)
            type1_count = send_to_targets(sock2, pkt1, SESSION_ANNOUNCE_TARGETS,
                                          'ANNO(type1)')
            logger.debug('[Session] ANNO(type1) 已发送到 %d 个目标', type1_count)
            time.sleep(0.3)

            pkt2 = (struct.pack('<III', 0x4F4E4E41, 1, 1)
                    + b'\x00'*8
                    + socket.inet_aton(ip)
                    + struct.pack('<I', 0x0D5AD030)
                    + b'\x00'*4
                    + struct.pack('<I', 0x0D5AD030)
                    + struct.pack('<I', 1)
                    + b'\x00'*32)
            type2_count = send_to_targets(sock2, pkt2, SESSION_ANNOUNCE_TARGETS,
                                          'ANNO(type2)')
            logger.debug('[Session] ANNO(type2) 已发送到 %d 个目标', type2_count)
            if first_cycle:
                targets = ', '.join(f'{host}:{port}'
                                    for host, port in SESSION_ANNOUNCE_TARGETS)
                logger.info(
                    '[Session] 首轮发送完成：ANNO(type1) len=%d sent=%d；'
                    'ANNO(type2) len=%d sent=%d；targets=%s',
                    len(pkt1), type1_count, len(pkt2), type2_count, targets)
                first_cycle = False
            time.sleep(0.7)
        except Exception as e:
            logger.error('[Session] 广播异常：%s', e, exc_info=True)
            break
    logger.info('[Session] 广播线程退出')


def build_session_reply(recipient_ip, msg_type):
    """构造教师端会话回复，目标地址同时写入 MESS 接收者字段。"""
    if msg_type == 0x1000:
        payload = struct.pack('<III', 0x0D, 0x1000, 0)
        payload += b'\x00'
    elif msg_type == 0x8000:
        # 连续桌面观看需要 TCPMode=1；均可通过环境变量覆盖。
        # 尾部状态值来自已验证样本；总长度严格保持 0x1B。
        payload = struct.pack('<III', 0x1B, 0x8000, 0)
        payload += struct.pack('<IH', TCP_COMM_MODE, TCP_COMM_PORT)
        payload += b'\x00' * 4
        payload += struct.pack('<I', 0x270034B0)
        payload += b'\x00'
    else:
        raise ValueError(f'不支持的会话回复类型：0x{msg_type:08X}')

    if len(payload) != struct.unpack_from('<I', payload)[0]:
        raise AssertionError('会话回复的声明长度与实际长度不一致')
    return (struct.pack('<III', 0x5353454D, 1, 1)
            + socket.inet_aton(recipient_ip)
            + payload)


def session_recv():
    logger.info('[SessionRecv] 启动')
    sock2.settimeout(1)
    while running:
        try:
            d, a = sock2.recvfrom(4096)
            sip, sp = a

            # 忽略本机发出的 ANNO 回包
            if sip == ip:
                continue

            if len(d) < 4:
                logger.warning('[SessionRecv] 包过短（%d 字节）from %s:%d', len(d), sip, sp)
                continue

            mag = struct.unpack('<I', d[:4])[0]

            if handle_feature_transaction(d, sip, sp, 'SessionRecv'):
                continue

            if mag == 0x49474F4C:  # LOGI
                already_logged_in = sip in students
                # 已登录学生会周期性重发 LOGI（相当于心跳），属常态——
                # 回复包照发，但日志降为 DEBUG，避免每次心跳刷 4 条 INFO。
                log = logger.debug if already_logged_in else logger.info
                log('[SessionRecv] LOGI from %s:%d%s', sip, sp,
                    '（周期重复）' if already_logged_in else '')

                # 1) 真实教师端第一条回复：msg_type=0x1000，总长 0x0d
                mess1 = build_session_reply(sip, 0x1000)
                sock2.sendto(mess1, (sip, SPORT))
                log('[MESS] type 0x1000 -> %s:%d, len=%d', sip, SPORT, len(mess1))
                time.sleep(0.05)

                # 2) 真实教师端第二条回复：msg_type=0x8000，总长 0x1b
                mess2 = build_session_reply(sip, 0x8000)
                sock2.sendto(mess2, (sip, SPORT))
                log('[MESS] type 0x8000 -> %s:%d, len=%d', sip, SPORT, len(mess2))
                time.sleep(0.05)

                if already_logged_in:
                    continue

                lg = bytes.fromhex('aa3a8dbe2b906645908ea29526218540')
                lp = struct.pack('<II', 0x544E504C, 0x10000) + struct.pack('<I', 20) + lg + b'\x02\x00\x00\x00\x00\x00\x00\x00\x50\x00\x00\x00\x3c\x00\x00\x00\x05\x00\x00\x00'
                sock.sendto(lp, (sip, PORT))
                logger.info('[LPNT] subtype=2 -> %s:%d', sip, PORT)

                lp2 = bytes(lp)
                lp2 = lp2[:28] + b'\x03\x00\x00\x00\x01\x00\x00\x00' + lp2[36:]
                sock.sendto(lp2, (sip, PORT))
                logger.info('[LPNT] subtype=3 -> %s:%d', sip, PORT)

                dm = build_dmoc()
                sock.sendto(dm, (sip, PORT))
                logger.info('[DMOC] -> %s:%d, len=%d', sip, PORT, len(dm))

                students[sip] = {'logged_in': True}
                logger.info('[Login] %s 登录成功，students=%s', sip, list(students.keys()))

                # 登录后自动请求学生信息（计算机名/MAC/用户/OS/CPU/内存）
                time.sleep(0.2)
                request_info(sip)

                threading.Thread(target=keep_alive_preview, args=(sip,), daemon=True).start()

            elif mag == 0x5353454D:  # MESS 学生端发来的消息
                handle_mess(d, sip, sp, 'SessionRecv')

            elif mag not in ROUTINE_MAGICS:
                # 非日常广播包才记录，减少噪音
                logger.warning(
                    '[SessionRecv] 未认证/非登录包 %s from %s:%d, len=%d\n%s',
                    magic_name(mag), sip, sp, len(d), hexdump(d[:256])
                )

        except socket.timeout:
            continue
        except Exception as e:
            if running:
                logger.error('[SessionRecv] 异常：%s', e, exc_info=True)
    logger.info('[SessionRecv] 退出')


def main_recv():
    global running
    logger.info('[MainRecv] 启动')
    while running:
        try:
            d, a = sock.recvfrom(4096)
            sip, sp = a

            # 过滤本机广播
            if sip == ip:
                continue

            if len(d) < 4:
                logger.warning('[MainRecv] 包过短（%d 字节）from %s:%d', len(d), sip, sp)
                continue

            mag = struct.unpack('<I', d[:4])[0]

            # 日常广播（OONC/NANC/CANC）直接跳过，不记录
            if mag in ROUTINE_MAGICS:
                continue

            if handle_feature_transaction(d, sip, sp, 'MainRecv'):
                continue

            if sip not in students:
                logger.warning(
                    '[MainRecv] 未登录学生 %s:%d 发送 %s',
                    sip, sp, magic_name(mag)
                )

            # TRMC/TRNT 是心跳/预览就绪包，数量很大，默认用 DEBUG
            if mag in (0x434D5254, 0x544E5254):
                logger.debug('[MainRecv] %s from %s:%d, len=%d',
                             magic_name(mag), sip, sp, len(d))
            else:
                logger.info('[MainRecv] %s from %s:%d, len=%d',
                            magic_name(mag), sip, sp, len(d))

            if mag == 0x4143414B:  # KACA
                logger.info('[MainRecv] KACA %s -> WACA', sip)
                sock.sendto(waca(sip), (sip, PORT))

            elif mag == 0x434D5254:  # TRMC
                logger.debug('[MainRecv] TRMC %s -> LPNT+DMOC', sip)
                lp = build_lpnt(3, True)
                dm = build_dmoc()
                sock.sendto(lp, (sip, PORT))
                time.sleep(0.05)
                sock.sendto(dm, (sip, PORT))

            elif mag == 0x544E5254:  # TRNT
                logger.debug('[MainRecv] TRNT %s 学生准备好预览', sip)

            elif mag == 0x544E4544:  # DENT
                if len(d) < 40:
                    logger.warning('[MainRecv] DENT 包过短：%d from %s', len(d), sip)
                    continue
                frame_seq = struct.unpack('<I', d[36:40])[0]
                state = previews.get(sip)
                if state and state['frame_seq'] == frame_seq:
                    part_count = (state['total'] + 1023) // 1024
                    missing = [index for index in range(part_count)
                               if index * 1024 not in state['received']]
                    pkt = build_srnt(frame_seq, complete=not missing,
                                     missing_parts=missing)
                    action = 'complete' if not missing else f'retry {len(missing)} parts'
                elif completed_preview_frames.get(sip) == frame_seq:
                    pkt = build_srnt(frame_seq, complete=True)
                    action = 'complete'
                else:
                    pkt = build_srnt(frame_seq, complete=False, missing_parts=None)
                    action = 'retry all'
                logger.info('[MainRecv] DENT %s frame=%d -> SRNT %s',
                            sip, frame_seq, action)
                sock.sendto(pkt, (sip, PORT))

            elif mag == 0x544E414C:  # LANT
                handle_tnal(d, sip)

            elif mag == 0x5353454D:  # MESS 学生端发来的消息
                handle_mess(d, sip, sp, 'MainRecv')

            else:
                logger.warning('[MainRecv] 未知包 %s from %s:%d, len=%d\n%s',
                               hex(mag), sip, sp, len(d), hexdump(d[:256]))

        except Exception as e:
            if running:
                logger.error('[MainRecv] 异常：%s', e, exc_info=True)
    logger.info('[MainRecv] 退出')


# -------------------- 命令行交互 --------------------

def _parse_lock_text(rest):
    """从 bs/bsperm/bsall 的原始剩余字符串解析 lock 标志和 text。

    rest 为 ip 之后的整段字符串（command_loop 以 maxsplit=2 切分）：
      '' / '0' / '1'       → 仅 lock 标志
      '0 消息' / '1 消息'  → lock + text
      '消息'               → lock=True + text
    """
    lock, text = True, None
    if rest:
        rest = rest.strip()
        if rest in ('0', '1'):
            lock = (rest == '1')
        elif rest[:2] in ('0 ', '1 '):
            lock = (rest[0] == '1')
            text = rest[2:].strip() or None
        else:
            text = rest
    return lock, text


def _parse_delay_text(rest):
    """解析 shutdown/reboot 的 '[倒计时秒数] [提示文字]'。

      ''          → (0, None)
      '30'        → (30, None)
      '30 请保存'  → (30, '请保存')
      '请保存'     → (0, '请保存')
    """
    delay, text = 0, None
    if rest:
        parts = rest.strip().split(maxsplit=1)
        if parts[0].isdigit():
            delay = int(parts[0])
            text = parts[1] if len(parts) > 1 else None
        else:
            text = rest.strip()
    return delay, text


def cmd_help():
    print('''可用命令：
  help / ?              显示帮助
  list / ls             列出已登录学生
  preview <ip>          请求指定学生的屏幕预览
  view_probe <ip> [port]  仅探测学生 TCP 观看端口，不发送观看请求
  view <ip> [port]      连续观看学生屏幕（V6 TCP/UMSP，默认 4806）
  view_stop <ip>        停止连续观看
  control <ip> [port]   打开交互式远程控制窗口（默认随机高位 UDP 端口）
  control_stop <ip>     停止远程控制
  mouse <ip> <动作> <x> <y> [data]  发送鼠标事件，坐标范围 0..65535
  key <ip> <vk> [press|down|up] [scan] [extended]  发送键盘事件
  all                   请求所有学生的屏幕预览
  msg <ip> <text>       向指定学生发送聊天消息
  info <ip> [0|1|2]     请求学生上报信息（0=全部 1=窗口列表 2=进程列表，登录后自动请求一次）
  ps <ip>               显示学生进程列表（先 info 请求过）
  wins <ip>             显示学生窗口列表（先 info 请求过）
  kill <ip> <pid|进程名> [f]   结束学生进程（f=1 强杀；f=0 先试 WM_CLOSE）
  closeapp <ip> <hwnd|标题关键字> [f]  结束学生应用程序（按窗口句柄或标题）
  openurl <ip> <网址|路径>   在学生机打开网页/文件（ShellExecute）
  run <ip> <路径> [参数] [show]  远程运行程序（show: 0=正常 1=最小化 2=最大化，路径含空格用引号）
  blackscreen / bs <ip> [lock=1|0] [text]   向指定学生发送黑屏安静（默认锁键鼠，10秒自动解锁）
  bsperm / bsp <ip> [lock=1|0] [text]       向指定学生发送永久黑屏安静（需手动 unlock）
  unlock <ip>           解锁指定学生的黑屏/键盘鼠标锁
  bsall [lock=1|0] [text]  对所有已登录学生发送黑屏安静
  unlock_all            对所有已登录学生发送解锁
  shutdown / sd <ip> [秒] [text]   关闭指定学生机（不带秒数=立即强制；带秒数=倒计时提示）
  reboot / rb <ip> [秒] [text]     重启指定学生机（参数同 shutdown）
  debug on / off        切换文件日志级别（默认 INFO，on=DEBUG 会详细记录并占空间）
  exit / quit / q       退出程序

  例：
    bs 192.168.2.139              黑屏 + 锁键鼠，10秒自动解
    bs 192.168.2.139 0            只黑屏不锁键鼠
    bs 192.168.2.139 1 请认真听课  黑屏锁键鼠 + 自定义文字
    view_probe 192.168.2.139     先确认学生观看端口已监听
    view 192.168.2.139           打开连续屏幕观看窗口
    control 192.168.2.139        打开窗口并开始鼠标/键盘远控
    mouse 192.168.2.139 move 32768 32768
    key 192.168.2.139 0x41 press  按一次 A 键
    shutdown 192.168.2.139        立即强制关机
    reboot 192.168.2.139 30 请保存作业  倒计时30秒重启并显示提示文字''')


def cmd_list():
    if not students:
        print('[命令] 当前无学生登录')
        return
    print('[命令] 已登录学生：')
    for i, (sip, st) in enumerate(students.items(), 1):
        info = st.get('info')
        if info:
            print(f"  {i}. {sip}  {info['name']}  用户:{info['user']}  MAC:{info['mac']}")
            print(f"      OS:{info['os']} {info['osver']}  CPU:{info['cpu_model']}  内存:{info['mem']}")
        else:
            print(f'  {i}. {sip}  (信息未获取，用 info {sip} 请求)')


def cmd_info(args):
    if not args:
        print('[命令] 用法：info <学生IP> [0|1|2]  (0=全部 1=窗口列表 2=进程列表)')
        return
    sip = args[0]
    if sip not in students:
        print(f'[命令] 学生 {sip} 未登录')
        return
    rtype = 0
    if len(args) > 1 and args[1] in ('0', '1', '2'):
        rtype = int(args[1])
    request_info(sip, rtype)
    print(f'[命令] 已向 {sip} 请求信息(rtype={rtype})，结果见日志窗口')


def _check_student(sip, usage):
    """校验学生已登录;第一个参数不像 IP 时提示可能漏填了 IP。"""
    if sip in students:
        return True
    if '.' not in sip:
        print(f'[命令] "{sip}" 不是有效的学生 IP——是不是漏填了 IP?用法:{usage}')
    else:
        print(f'[命令] 学生 {sip} 未登录')
    return False


def _parse_run_args(rest):
    """解析 run 的 '<路径> [参数...] [show]'。路径含空格时用双引号包住。

    show 取末尾独立的 0/1/2（0=正常 1=最小化 2=最大化），其余原样作为程序参数。
    """
    rest = (rest or '').strip()
    if not rest:
        return '', '', 0
    if rest.startswith('"'):
        end = rest.find('"', 1)
        if end > 0:
            path, rest = rest[1:end], rest[end + 1:].strip()
        else:
            path, rest = rest[1:], ''
    else:
        parts = rest.split(maxsplit=1)
        path = parts[0]
        rest = parts[1] if len(parts) > 1 else ''
    show = 0
    if rest in ('0', '1', '2'):
        show, rest = int(rest), ''
    elif rest.endswith((' 0', ' 1', ' 2')):
        show, rest = int(rest[-1]), rest[:-2].rstrip()
    return path, rest, show


def _parse_target_force(rest):
    """'<target> [force]' → (target, force)。force 默认 1，仅识别末尾独立的 0/1。"""
    force = 1
    rest = (rest or '').strip()
    if rest.endswith(' 0'):
        force, rest = 0, rest[:-2].strip()
    elif rest.endswith(' 1'):
        force, rest = 1, rest[:-2].strip()
    return rest, force


def cmd_kill(args):
    """kill <ip> <pid|进程名> [force=1|0]——按 pid 或已建档进程名结束进程。"""
    if len(args) < 2:
        print('[命令] 用法：kill <学生IP> <pid|进程名> [force=1|0]')
        return
    sip = args[0]
    if not _check_student(sip, 'kill <学生IP> <pid|进程名> [force=1|0]'):
        return
    target, force = _parse_target_force(args[1])
    if not target:
        print('[命令] 用法：kill <学生IP> <pid|进程名> [force=1|0]')
        return
    if target.isdigit():
        send_kill(sip, pid=int(target), force=force)
        return
    # 按进程名：查已建档进程列表（info <ip> 2）
    procs = students[sip].get('processes')
    if not procs:
        print(f'[命令] 无 {sip} 的进程列表，先 info {sip} 2 请求')
        return
    matches = [(p, n) for p, n in procs if n.lower() == target.lower()]
    if not matches:  # 精确匹配不到再试包含匹配
        matches = [(p, n) for p, n in procs if target.lower() in n.lower()]
    if not matches:
        print(f'[命令] 进程列表中找不到 "{target}"，可先 info {sip} 2 刷新')
        return
    for pid, name in matches:
        send_kill(sip, pid=pid, force=force)
        time.sleep(0.03)
    print(f'[命令] 已对 {len(matches)} 个匹配进程发送结束命令（可用 info {sip} 2 验证）')


def cmd_closeapp(args):
    """closeapp <ip> <hwnd|标题关键字> [force=1|0]——按窗口结束应用程序。"""
    if len(args) < 2:
        print('[命令] 用法：closeapp <学生IP> <hwnd|窗口标题关键字> [force=1|0]')
        return
    sip = args[0]
    if not _check_student(sip, 'closeapp <学生IP> <hwnd|窗口标题关键字> [force=1|0]'):
        return
    target, force = _parse_target_force(args[1])
    if not target:
        print('[命令] 用法：closeapp <学生IP> <hwnd|窗口标题关键字> [force=1|0]')
        return
    try:
        hwnd = int(target, 0)  # 支持 0x 前缀或十进制
        send_kill(sip, hwnd=hwnd, force=force)
        return
    except ValueError:
        pass
    # 按标题关键字：查已建档窗口列表（info <ip> 1）
    wins = students[sip].get('windows')
    if not wins:
        print(f'[命令] 无 {sip} 的窗口列表，先 info {sip} 1 请求')
        return
    matches = [(h, t) for h, t in wins if target.lower() in t.lower()]
    if not matches:
        print(f'[命令] 窗口列表中找不到 "{target}"，可先 info {sip} 1 刷新')
        return
    if len(matches) > 1:
        print(f'[命令] 匹配到 {len(matches)} 个窗口，取第一个：')
        for h, t in matches[:5]:
            print(f'    0x{h:08X}  {t}')
    hwnd, title = matches[0]
    print(f'[命令] 匹配窗口：0x{hwnd:08X} {title}')
    send_kill(sip, hwnd=hwnd, force=force)


def cmd_ps(args):
    """显示已收集的进程列表（type 7，pid+exe名）。"""
    if not args:
        print('[命令] 用法：ps <学生IP>')
        return
    sip = args[0]
    procs = students.get(sip, {}).get('processes')
    if not procs:
        print(f'[命令] 无 {sip} 的进程列表（先 info {sip} 2 请求）')
        return
    print(f'[命令] {sip} 进程列表（{len(procs)} 个）：')
    for pid, name in procs:
        print(f'  {pid:>6}  {name}')


def cmd_wins(args):
    """显示已收集的窗口列表（type 6，hwnd+标题）。"""
    if not args:
        print('[命令] 用法：wins <学生IP>')
        return
    sip = args[0]
    wins = students.get(sip, {}).get('windows')
    if not wins:
        print(f'[命令] 无 {sip} 的窗口列表（先 info {sip} 1 请求）')
        return
    print(f'[命令] {sip} 窗口列表（{len(wins)} 个）：')
    for hwnd, title in wins:
        print(f'  0x{hwnd:08X}  {title}')


def cmd_preview(args):
    if not args:
        print('[命令] 用法：preview <学生IP>')
        return
    sip = args[0]
    request_preview(sip)
    print(f'[命令] 已向 {sip} 请求预览')


def cmd_view(args):
    if not args:
        print('[命令] 用法：view <学生IP> [TCP端口]')
        return
    sip = args[0]
    try:
        port = int(args[1].strip(), 0) if len(args) > 1 else TCP_COMM_PORT
        if not 1 <= port <= 0xFFFF:
            raise ValueError('端口必须在 1..65535')
        if start_remote_view(sip, port):
            print(f'[观看] 已启动 {sip}:{port}，正在连接；画面由 ffplay 显示')
    except ValueError as e:
        print(f'[观看] 参数错误：{e}')
    except OSError as e:
        print(f'[观看] 启动失败：{e}')


def cmd_view_probe(args):
    if not args:
        print('[命令] 用法：view_probe <学生IP> [TCP端口]')
        return
    sip = args[0]
    try:
        port = int(args[1].strip(), 0) if len(args) > 1 else TCP_COMM_PORT
        if not 1 <= port <= 0xFFFF:
            raise ValueError('端口必须在 1..65535')
        if not _check_student(sip, 'view_probe <学生IP> [TCP端口]'):
            return
        reachable, detail = probe_remote_view(sip, port)
        if reachable:
            print(f'[观看] 探测成功：{sip}:{port} 正在监听，可以执行 view {sip}')
        else:
            print(f'[观看] 探测失败：{sip}:{port} 未监听（{detail}）；未发送观看请求')
    except (ValueError, OSError) as e:
        print(f'[观看] 探测参数错误：{e}')


def cmd_control(args):
    if not args:
        print('[命令] 用法：control <学生IP> [UDP端口]')
        return
    sip = args[0]
    try:
        port = int(args[1].strip(), 0) if len(args) > 1 else None
        if port is not None and not 1 <= port <= 0xFFFF:
            raise ValueError('端口必须在 1..65535')
        if not _check_student(sip, 'control <学生IP> [UDP端口]'):
            return
        with remote_state_lock:
            session = remote_views.get(sip)
        if session is None:
            if not start_remote_view(sip):
                print('[远控] 未发送 MCMD：观看通道尚未建立，避免学生端进入不完整的远控状态')
                return
            with remote_state_lock:
                session = remote_views.get(sip)
        if session is not None:
            session.enable_interactive_player()
        if session is None or not session.connected_event.wait(6.0):
            print('[远控] 未发送 MCMD：等待屏幕 TCP 通道超时，请先执行 view_probe 后重试')
            return
        selected_port = start_remote_control(sip, port)
        if selected_port:
            print(f'[远控] {sip}:{selected_port} 已启动；在远程控制窗口内可直接操作鼠标和键盘')
    except (ValueError, OSError) as e:
        print(f'[远控] 启动失败：{e}')


def cmd_mouse(args):
    if len(args) < 2:
        print('[命令] 用法：mouse <学生IP> <动作> <x> <y> [data]')
        return
    sip = args[0]
    parts = args[1].split()
    if len(parts) < 3:
        print('[命令] 用法：mouse <学生IP> <动作> <x> <y> [data]')
        return
    try:
        action = parts[0]
        x, y = int(parts[1], 0), int(parts[2], 0)
        data = int(parts[3], 0) if len(parts) > 3 else 0
        if send_remote_mouse(sip, action, x, y, data):
            print(f'[远控] mouse {action} -> {sip} ({x},{y})')
    except (ValueError, OSError) as e:
        print(f'[远控] 鼠标事件失败：{e}')


def cmd_key(args):
    if len(args) < 2:
        print('[命令] 用法：key <学生IP> <vk> [press|down|up] [scan] [extended=0|1]')
        return
    sip = args[0]
    parts = args[1].split()
    try:
        virtual_key = int(parts[0], 0)
        action = parts[1].lower() if len(parts) > 1 else 'press'
        if action not in ('press', 'down', 'up'):
            raise ValueError('动作必须是 press/down/up')
        scan_code = int(parts[2], 0) if len(parts) > 2 else None
        extended = bool(int(parts[3], 0)) if len(parts) > 3 else False
        if action in ('press', 'down'):
            if not send_remote_key(sip, virtual_key, False, scan_code, extended):
                return
        if action == 'press':
            time.sleep(0.03)
        if action in ('press', 'up'):
            if not send_remote_key(sip, virtual_key, True, scan_code, extended):
                return
        print(f'[远控] key vk=0x{virtual_key:02X} {action} -> {sip}')
    except (ValueError, OSError) as e:
        print(f'[远控] 键盘事件失败：{e}')


def cmd_all():
    if not students:
        print('[命令] 当前无学生登录')
        return
    for sip in list(students.keys()):
        request_preview(sip)
        time.sleep(0.05)
    print(f'[命令] 已向 {len(students)} 个学生请求预览')


def cmd_debug(args):
    if not args or args[0].lower() not in ('on', 'off'):
        print(f'[命令] 用法：debug on/off（当前文件日志级别：{logging.getLevelName(FILE_LOG_LEVEL)}）')
        return
    if args[0].lower() == 'on':
        set_file_log_level(logging.DEBUG)
        print('[命令] 已开启 DEBUG 日志（文件会变大）')
    else:
        set_file_log_level(logging.INFO)
        print('[命令] 已关闭 DEBUG 日志，仅保留 INFO 及以上')



def command_loop():
    global running
    print('教师端已启动，输入 help 查看命令')
    while running:
        try:
            line = input('teacher> ').strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not line:
            continue
        parts = line.split(maxsplit=2)
        cmd = parts[0].lower()
        args = parts[1:]

        if cmd in ('help', '?', 'h'):
            cmd_help()
        elif cmd in ('list', 'ls', 'students'):
            cmd_list()
        elif cmd == 'preview':
            cmd_preview(args)
        elif cmd == 'view_probe':
            cmd_view_probe(args)
        elif cmd in ('view', 'watch'):
            cmd_view(args)
        elif cmd in ('view_stop', 'unview'):
            if not args:
                print('[命令] 用法：view_stop <学生IP>')
            else:
                stop_remote_view(args[0])
                print(f'[观看] 已停止 {args[0]}')
        elif cmd in ('control', 'ctrl'):
            cmd_control(args)
        elif cmd in ('control_stop', 'ctrl_stop'):
            if not args:
                print('[命令] 用法：control_stop <学生IP>')
            else:
                stop_remote_control(args[0])
                print(f'[远控] 已停止 {args[0]}')
        elif cmd == 'mouse':
            cmd_mouse(args)
        elif cmd == 'key':
            cmd_key(args)
        elif cmd == 'all':
            cmd_all()
        elif cmd == 'debug':
            cmd_debug(args)
        elif cmd == 'msg':
            if len(args) < 2:
                print('[命令] 用法：msg <学生IP> <消息内容>')
            else:
                send_chat(args[0], args[1])
        elif cmd == 'info':
            cmd_info(args)
        elif cmd == 'ps':
            cmd_ps(args)
        elif cmd == 'wins':
            cmd_wins(args)
        elif cmd == 'kill':
            cmd_kill(args)
        elif cmd == 'closeapp':
            cmd_closeapp(args)
        elif cmd in ('openurl', 'open'):
            if len(args) < 2:
                print('[命令] 用法：openurl <学生IP> <网址|文件路径>')
            elif _check_student(args[0], 'openurl <学生IP> <网址|文件路径>'):
                send_open_url(args[0], args[1])
        elif cmd == 'run':
            if len(args) < 2:
                print('[命令] 用法：run <学生IP> <程序路径> [参数...] [show=0|1|2]（路径含空格用双引号）')
            elif _check_student(args[0], 'run <学生IP> <程序路径> [参数] [show]'):
                path, pargs, show = _parse_run_args(args[1])
                if not path:
                    print('[命令] 用法：run <学生IP> <程序路径> [参数...] [show=0|1|2]')
                else:
                    send_run_program(args[0], path, pargs, show)
        elif cmd in ('blackscreen', 'bs'):
            if len(args) < 1:
                print('[命令] 用法：blackscreen <学生IP> [lock=1|0] [提示文字]')
            else:
                lock, text = _parse_lock_text(args[1] if len(args) > 1 else '')
                send_blackscreen(args[0], lock_input=lock, timeout=10, text=text)
        elif cmd in ('bsperm', 'bsp'):
            if len(args) < 1:
                print('[命令] 用法：bsperm <学生IP> [lock=1|0] [提示文字]')
            else:
                lock, text = _parse_lock_text(args[1] if len(args) > 1 else '')
                send_blackscreen(args[0], lock_input=lock, timeout=0, text=text)
        elif cmd == 'unlock':
            if len(args) < 1:
                print('[命令] 用法：unlock <学生IP>')
            else:
                send_unlock(args[0])
        elif cmd == 'bsall':
            if not students:
                print('[命令] 当前无学生登录')
            else:
                lock, text = _parse_lock_text(args[0] if args else '')
                for sip in list(students.keys()):
                    send_blackscreen(sip, lock_input=lock, timeout=10, text=text)
                    time.sleep(0.05)
        elif cmd == 'unlock_all':
            if not students:
                print('[命令] 当前无学生登录')
            else:
                for sip in list(students.keys()):
                    send_unlock(sip)
                    time.sleep(0.05)
        elif cmd in ('shutdown', 'sd'):
            if len(args) < 1:
                print('[命令] 用法：shutdown <学生IP> [倒计时秒数] [提示文字]')
            else:
                delay, text = _parse_delay_text(args[1] if len(args) > 1 else '')
                send_shutdown(args[0], reboot=False, delay=delay,
                              force=(delay == 0), text=text)
        elif cmd in ('reboot', 'rb'):
            if len(args) < 1:
                print('[命令] 用法：reboot <学生IP> [倒计时秒数] [提示文字]')
            else:
                delay, text = _parse_delay_text(args[1] if len(args) > 1 else '')
                send_shutdown(args[0], reboot=True, delay=delay,
                              force=(delay == 0), text=text)
        elif cmd in ('exit', 'quit', 'q'):
            break
        else:
            print(f'[命令] 未知命令：{cmd}，输入 help 查看帮助')


# ==================== 图形界面（GUI） ====================
# 以下为 teacher_sim 的图形前端，由 build_gui.py 与协议引擎合并为单文件。
import tkinter as tk
from tkinter import ttk, filedialog
import tkinter.font as tkfont
import queue
import glob
import math
import re
import datetime
import traceback as _traceback
from PIL import ImageDraw, ImageTk

APP_TITLE = '极域课堂管理系统软件V6.0 2016 豪华版'
IS_MAC = (sys.platform == 'darwin')
IS_WIN = (os.name == 'nt')

# 配色：还原原版教师端的白色/浅灰底 + 蓝色高亮
C_BG = '#F0F0F0'
C_WHITE = '#FFFFFF'
C_TOOLBAR = '#F7F7F7'
C_HEADER = '#E8E8E8'
C_BORDER = '#D3D7DC'
C_TEXT = '#333333'
C_MUTED = '#888888'
C_BLUE = '#2E8FE6'
C_BLUE_DARK = '#1F6FBF'
C_BLUE_LIGHT = '#DDEEFC'
C_HOVER = '#EAF4FD'
C_GREEN = '#3DA35D'
C_RED = '#D9534F'
C_ORANGE = '#E08A2E'

FONT_FAMILY = 'TkDefaultFont'
FONTS = {}
ICON_CACHE = {}
ICON_IMAGES = {}
_ICON_IMAGE_BY_TKNAME = {}


def _init_fonts(root):
    """在 Tk 根窗口创建后选择最合适的中文字体并建立字体表。"""
    global FONT_FAMILY
    try:
        families = set(tkfont.families(root))
    except Exception:
        families = set()
    for name in ('Microsoft YaHei UI', 'Microsoft YaHei', 'PingFang SC',
                 'Hiragino Sans GB', 'Heiti SC', 'Noto Sans CJK SC',
                 'Source Han Sans SC', 'WenQuanYi Micro Hei', 'SimHei',
                 'Arial Unicode MS', 'Arial'):
        if name in families:
            FONT_FAMILY = name
            break
    else:
        FONT_FAMILY = 'TkDefaultFont'
    for key, size, weight in (
        ('title', 10, 'normal'),
        ('tool', 10, 'normal'),
        ('text', 9, 'normal'),
        ('text_b', 9, 'bold'),
        ('small', 8, 'normal'),
        ('small_b', 8, 'bold'),
        ('body', 10, 'normal'),
        ('body_b', 10, 'bold'),
        ('heading', 12, 'bold'),
        ('large_b', 14, 'bold'),
    ):
        FONTS[key] = tkfont.Font(root=root, family=FONT_FAMILY,
                                 size=size, weight=weight)


def _round_rect_polygon(x0, y0, x1, y1, r, steps=5):
    """生成用于 Canvas smooth polygon 的圆角矩形点列。"""
    r = max(0, min(r, (x1 - x0) / 2.0, (y1 - y0) / 2.0))
    pts = []
    corners = [
        (x1 - r, y0 + r, -90, 0),
        (x1 - r, y1 - r, 0, 90),
        (x0 + r, y1 - r, 90, 180),
        (x0 + r, y0 + r, 180, 270),
    ]
    for cx, cy, a0, a1 in corners:
        for i in range(steps + 1):
            ang = math.radians(a0 + (a1 - a0) * i / steps)
            pts.extend((cx + r * math.cos(ang), cy + r * math.sin(ang)))
    return pts


def draw_round_rect(canvas, x0, y0, x1, y1, r, **kwargs):
    pts = _round_rect_polygon(x0, y0, x1, y1, r)
    return canvas.create_polygon(pts, smooth=True, **kwargs)


def _star_points(cx, cy, r_out, r_in, n=5):
    pts = []
    for i in range(n * 2):
        ang = -math.pi / 2 + i * math.pi / n
        r = r_out if i % 2 == 0 else r_in
        pts.extend((cx + r * math.cos(ang), cy + r * math.sin(ang)))
    return pts


def _draw_icon(icon_name, d, S, size):
    """以 64x64 逻辑坐标绘制图标；S 为放大倍数（超采样抗锯齿）。"""
    def sc(v):
        return v * S

    def rr(x0, y0, x1, y1, r, fill, outline=None, width=0):
        d.rounded_rectangle((sc(x0), sc(y0), sc(x1), sc(y1)), radius=sc(r),
                            fill=fill, outline=outline,
                            width=max(1, int(width * S)) if outline else 0)

    def el(x0, y0, x1, y1, fill, outline=None, width=0):
        d.ellipse((sc(x0), sc(y0), sc(x1), sc(y1)), fill=fill,
                  outline=outline, width=max(1, int(width * S)) if outline else 0)

    def rect(x0, y0, x1, y1, fill, outline=None, width=0):
        d.rectangle((sc(x0), sc(y0), sc(x1), sc(y1)), fill=fill,
                    outline=outline, width=max(1, int(width * S)) if outline else 0)

    def line(x0, y0, x1, y1, fill, width=2):
        d.line((sc(x0), sc(y0), sc(x1), sc(y1)), fill=fill,
               width=max(1, int(width * S)))

    def pg(points, fill, outline=None, width=0):
        p = [(sc(x), sc(y)) for x, y in points]
        d.polygon(p, fill=fill, outline=outline,
                  width=max(1, int(width * S)) if outline else 0)

    def arc(x0, y0, x1, y1, a0, a1, fill, width=2):
        d.arc((sc(x0), sc(y0), sc(x1), sc(y1)), a0, a1, fill=fill,
              width=max(1, int(width * S)))

    blue = '#2F8FE8'
    blue_d = '#1F65B0'
    blue_l = '#8FCBF7'
    silver = '#C9CED5'
    silver_d = '#8B949E'
    gold = '#F2C14E'
    green = '#5FB65A'
    orange = '#F08B32'
    dark = '#3B4652'
    white = '#FFFFFF'
    red = '#E2574C'
    gray = '#DDE2E8'

    if icon_name == 'screen_broadcast':
        rr(5, 11, 59, 43, 5, blue_d)
        rr(8, 14, 56, 40, 3, blue_l)
        rr(11, 17, 53, 37, 2, '#EAF6FF')
        rect(28, 43, 36, 51, silver_d)
        rr(18, 51, 46, 56, 2, silver_d)
        el(44, 22, 50, 28, red)
        arc(40, 18, 54, 32, 300, 60, red, 2)
        arc(36, 14, 58, 36, 305, 55, red, 2)
        line(16, 21, 28, 21, blue, 2)
        line(16, 26, 26, 26, blue, 2)
        line(16, 31, 24, 31, blue, 2)

    elif icon_name == 'voice':
        pg([(9, 27), (22, 27), (38, 13), (38, 51), (22, 37), (9, 37)], blue)
        el(15, 17, 28, 32, blue_d)
        rr(13, 37, 20, 51, 3, dark)
        arc(36, 22, 53, 42, 300, 60, blue_d, 3)
        arc(39, 15, 61, 49, 300, 60, blue_l, 3)

    elif icon_name == 'student_demo':
        rr(8, 8, 56, 40, 4, blue)
        rr(11, 11, 53, 37, 2, '#F4FBFF')
        line(25, 39, 23, 47, blue_d, 3)
        line(39, 39, 41, 47, blue_d, 3)
        rr(17, 46, 47, 51, 2, silver_d)
        el(26, 17, 38, 29, '#F3C89C')
        pg([(21, 37), (23, 29), (41, 29), (43, 37)], blue_d)
        el(32, 35, 44, 57, red)
        line(44, 43, 51, 50, red, 3)

    elif icon_name == 'cinema':
        el(11, 7, 53, 49, silver_d)
        el(16, 12, 48, 44, '#F2F3F5')
        el(31, 14, 33, 16, silver_d)
        el(28, 24, 36, 32, silver_d)
        el(17, 22, 23, 28, silver_d)
        el(17, 32, 23, 38, silver_d)
        el(41, 22, 47, 28, silver_d)
        el(41, 32, 47, 38, silver_d)
        rr(8, 46, 56, 57, 3, dark)
        for i in range(4):
            rect(13 + i * 11, 49, 18 + i * 11, 54, '#F3F3F3')
        el(28, 26, 36, 34, blue)

    elif icon_name == 'video_live':
        rr(7, 17, 43, 47, 5, blue)
        rr(10, 20, 40, 44, 3, blue_l)
        el(19, 22, 35, 40, '#22313F')
        el(22, 25, 32, 37, blue)
        el(25, 28, 29, 32, '#D6F0FF')
        pg([(43, 27), (57, 18), (57, 46), (43, 37)], silver_d)
        el(36, 10, 42, 16, red)
        rr(8, 48, 42, 52, 2, blue_d)

    elif icon_name == 'whiteboard':
        rr(5, 9, 59, 45, 4, blue)
        rr(8, 12, 56, 42, 2, blue_l)
        rr(11, 15, 53, 39, 1, '#FBFEFF')
        pg([(16, 35), (38, 13), (43, 18), (21, 40)], gold)
        pg([(16, 35), (21, 40), (13, 42)], '#F3E3A1')
        pg([(38, 13), (43, 18), (46, 15), (41, 10)], '#D9972F')
        line(9, 48, 55, 48, silver_d, 2)
        rr(26, 46, 38, 48, 1, blue_d)

    elif icon_name == 'monitor':
        el(24, 7, 40, 23, '#F0C49A')
        pg([(15, 45), (17, 26), (47, 26), (49, 45)], blue)
        line(18, 29, 28, 36, blue_l, 3)
        el(30, 28, 48, 46, '#F7FBFF', outline=blue_d, width=2)
        line(47, 45, 55, 53, blue_d, 3)
        el(34, 32, 44, 42, blue_l)
        line(10, 54, 34, 54, silver_d, 2)
        line(14, 58, 30, 58, silver_d, 2)

    elif icon_name == 'remote':
        rr(5, 9, 59, 53, 5, blue_d)
        rr(8, 12, 56, 50, 3, '#1D2630')
        rr(8, 12, 56, 20, 3, blue)
        el(12, 14, 16, 18, '#EAF5FF')
        el(18, 14, 22, 18, '#EAF5FF')
        line(17, 29, 26, 35, '#E8F4FF', 2)
        line(17, 41, 26, 35, '#E8F4FF', 2)
        line(31, 43, 47, 43, '#E8F4FF', 2)

    elif icon_name == 'discuss':
        rr(4, 9, 43, 36, 8, blue)
        pg([(12, 34), (13, 46), (25, 35)], blue)
        for i in range(3):
            el(11 + i * 10, 20, 16 + i * 10, 25, white)
        rr(25, 25, 60, 48, 8, '#F4F6F8', outline=silver_d, width=1)
        pg([(49, 46), (52, 56), (40, 47)], '#F4F6F8', outline=silver_d, width=1)
        for i in range(3):
            el(32 + i * 8, 35, 36 + i * 8, 39, blue_d)

    elif icon_name == 'groups':
        el(15, 10, 29, 24, '#F0C49A')
        pg([(5, 42), (7, 27), (37, 27), (39, 42)], blue)
        el(37, 12, 51, 26, '#F0C49A')
        pg([(29, 44), (31, 29), (59, 29), (61, 44)], blue_d)
        el(12, 31, 22, 41, blue_l)
        el(44, 33, 54, 43, '#F3D09A')
        line(8, 47, 60, 47, silver_d, 2)

    elif icon_name == 'exam':
        rr(10, 6, 49, 56, 4, '#F4F6F8', outline=silver_d, width=1.5)
        rr(15, 6, 44, 13, 2, blue)
        for i in range(3):
            line(16, 20 + i * 8, 42, 20 + i * 8, silver_d, 2)
        line(16, 44, 32, 44, silver_d, 2)
        el(33, 34, 57, 58, blue, outline=white, width=2)
        el(37, 38, 53, 54, white)
        line(45, 46, 45, 40, blue_d, 2)
        line(45, 46, 50, 49, blue_d, 2)

    elif icon_name == 'survey':
        rr(7, 8, 57, 56, 4, '#F4F6F8', outline=silver_d, width=1.5)
        rr(12, 13, 52, 18, 2, blue)
        rr(12, 23, 46, 28, 2, green)
        rr(12, 33, 52, 38, 2, orange)
        rr(12, 43, 38, 48, 2, blue_l)

    elif icon_name == 'quiz':
        el(24, 8, 40, 24, '#F0C49A')
        pg([(13, 52), (16, 28), (48, 28), (51, 52)], blue)
        el(17, 33, 30, 46, blue_l)
        pg([(46, 22), (49, 29), (57, 30), (51, 35), (53, 43), (46, 39),
            (39, 43), (41, 35), (35, 30), (43, 29)], gold)
        line(8, 56, 56, 56, silver_d, 2)

    elif icon_name in ('distribute', 'collect'):
        rr(9, 7, 41, 55, 3, '#F4F6F8', outline=silver_d, width=1.5)
        rr(14, 7, 36, 14, 2, blue)
        for i in range(4):
            line(15, 22 + i * 7, 35, 22 + i * 7, silver_d, 2)
        if icon_name == 'distribute':
            pg([(35, 28), (47, 28), (47, 20), (59, 33), (47, 46), (47, 38),
                (35, 38)], green, outline=white, width=1)
        else:
            pg([(41, 28), (29, 28), (29, 20), (17, 33), (29, 46), (29, 38),
                (41, 38)], orange, outline=white, width=1)

    elif icon_name == 'blackscreen':
        rr(4, 7, 60, 45, 5, '#2B3440')
        rr(8, 11, 56, 41, 3, '#8E1F1F')
        rr(11, 14, 53, 38, 2, '#3D0E0E')
        el(24, 19, 40, 35, red)
        el(29, 24, 35, 30, '#FFD7D2')
        rect(28, 45, 36, 52, '#59636E')
        rr(18, 52, 46, 57, 2, '#59636E')

    elif icon_name == 'unblackscreen':
        rr(4, 7, 60, 45, 5, blue_d)
        rr(8, 11, 56, 41, 3, blue_l)
        rr(11, 14, 53, 38, 2, '#DDF2FF')
        el(25, 20, 39, 34, white, outline=blue_d, width=2)
        line(32, 24, 32, 29, blue_d, 2)
        line(32, 29, 36, 31, blue_d, 2)
        rect(28, 45, 36, 52, silver_d)
        rr(18, 52, 46, 57, 2, silver_d)

    elif icon_name == 'autoconnect':
        rr(6, 12, 35, 37, 4, silver_d)
        rr(9, 15, 32, 34, 2, '#E9EDF1')
        rect(18, 37, 24, 45, silver_d)
        rr(11, 44, 30, 48, 1, silver_d)
        rr(33, 23, 59, 40, 3, '#E8EDF2', outline=silver_d, width=1.5)
        el(44, 26, 48, 30, green)
        el(50, 26, 54, 30, blue)
        line(37, 35, 55, 35, silver_d, 2)
        line(31, 29, 39, 29, green, 2)

    elif icon_name == 'classmanage':
        el(20, 8, 34, 22, '#F0C49A')
        pg([(10, 46), (12, 26), (42, 26), (44, 46)], blue)
        el(38, 16, 52, 30, '#F0C49A')
        pg([(33, 50), (35, 33), (59, 33), (61, 50)], blue_d)
        rr(7, 9, 31, 28, 4, '#F4F6F8', outline=silver_d, width=1.5)
        line(12, 15, 26, 15, blue, 2)
        line(12, 20, 22, 20, blue, 2)

    elif icon_name == 'stop':
        el(6, 6, 58, 58, white, outline=red, width=5)
        line(18, 18, 46, 46, red, 5)

    elif icon_name == 'mic':
        rr(25, 7, 39, 38, 7, '#7A8794')
        rr(28, 10, 36, 33, 4, '#C9D1DA')
        arc(18, 22, 46, 46, 0, 180, '#5E6B78', 4)
        line(32, 46, 32, 55, '#5E6B78', 4)
        rr(22, 54, 42, 58, 2, '#5E6B78')

    elif icon_name == 'speaker':
        pg([(7, 25), (18, 25), (31, 13), (31, 51), (18, 39), (7, 39)], '#66727F')
        el(8, 31, 22, 45, '#8693A0')
        arc(30, 20, 50, 44, 300, 60, blue, 3)
        arc(34, 12, 59, 52, 300, 60, blue_l, 3)

    elif icon_name == 'clock':
        el(6, 6, 58, 58, blue_d)
        el(9, 9, 55, 55, '#F7FBFF')
        line(32, 32, 32, 19, blue_d, 3)
        line(32, 32, 43, 38, blue_d, 3)
        el(29, 29, 35, 35, blue_d)

    elif icon_name == 'people':
        el(12, 9, 26, 23, '#F0C49A')
        pg([(3, 47), (5, 27), (33, 27), (35, 47)], blue)
        el(39, 11, 53, 25, '#F0C49A')
        pg([(30, 49), (32, 29), (60, 29), (62, 49)], '#8FC4EF')

    elif icon_name == 'avatar':
        el(0, 0, 64, 64, '#EAF0F6')
        el(22, 12, 42, 32, '#B9C6D4')
        el(12, 36, 52, 74, '#C3CFDC')
        el(22, 12, 42, 32, '#B9C6D4')
        arc(12, 36, 52, 76, 180, 360, '#C3CFDC', 0)

    elif icon_name == 'avatar_small':
        el(0, 0, 64, 64, '#E3EBF4')
        el(23, 13, 41, 31, '#9FB3C8')
        el(14, 36, 50, 72, '#AFC0D2')

    elif icon_name == 'gear':
        el(15, 15, 49, 49, '#7E8A97')
        for i in range(8):
            ang = i * math.pi / 4
            cx = 32 + 17 * math.cos(ang)
            cy = 32 + 17 * math.sin(ang)
            el(cx - 5, cy - 5, cx + 5, cy + 5, '#7E8A97')
        el(25, 25, 39, 39, '#E8EAED')

    elif icon_name == 'help':
        el(6, 6, 58, 58, blue_d)
        el(10, 10, 54, 54, blue)
        arc(22, 17, 42, 37, 180, 20, white, 4)
        line(32, 34, 32, 40, white, 4)
        el(29, 45, 35, 51, white)

    elif icon_name == 'chevron':
        line(19, 24, 32, 37, '#8A8F96', 4)
        line(32, 37, 45, 24, '#8A8F96', 4)
        line(19, 37, 32, 50, '#B4B9BF', 4)
        line(32, 50, 45, 37, '#B4B9BF', 4)

    elif icon_name in ('win_min', 'win_max', 'win_restore', 'win_close',
                       'win_min_w', 'win_max_w', 'win_restore_w', 'win_close_w'):
        color = '#FFFFFF' if icon_name.endswith('_w') else '#5F6368'
        base = icon_name.replace('_w', '')
        if base == 'win_min':
            line(18, 32, 46, 32, color, 3.5)
        elif base == 'win_max':
            rect(18, 18, 46, 46, None, outline=color, width=3.5)
        elif base == 'win_restore':
            rect(16, 22, 40, 46, None, outline=color, width=3.5)
            rect(24, 16, 48, 40, None, outline=color, width=3.5)
        elif base == 'win_close':
            line(19, 19, 45, 45, color, 3.5)
            line(45, 19, 19, 45, color, 3.5)

    elif icon_name == 'error':
        el(6, 6, 58, 58, '#E74C3C')
        el(9, 9, 55, 55, '#EE5A4A')
        line(22, 22, 42, 42, white, 4.5)
        line(42, 22, 22, 42, white, 4.5)

    elif icon_name == 'info':
        el(6, 6, 58, 58, blue_d)
        el(9, 9, 55, 55, blue)
        el(28, 17, 36, 25, white)
        rr(29, 29, 35, 47, 2, white)

    elif icon_name == 'question':
        el(6, 6, 58, 58, blue_d)
        el(9, 9, 55, 55, '#4AA3E8')
        arc(22, 17, 42, 37, 180, 20, white, 4)
        line(32, 34, 32, 40, white, 4)
        el(29, 45, 35, 51, white)

    elif icon_name == 'title_app':
        rr(4, 8, 60, 46, 6, blue_d)
        rr(7, 11, 57, 43, 4, blue_l)
        rr(10, 14, 54, 40, 2, '#EAF6FF')
        el(18, 21, 30, 33, blue)
        el(24, 27, 40, 42, '#1F65B0')
        line(26, 46, 38, 46, silver_d, 2)

    elif icon_name == 'lock':
        rr(16, 28, 48, 55, 5, '#C99A2E')
        arc(21, 11, 43, 39, 180, 360, '#9A7A2E', 5)
        el(29, 37, 35, 43, '#F6E3A5')

    elif icon_name == 'unlock':
        rr(16, 28, 48, 55, 5, '#8A99A8')
        arc(21, 11, 43, 39, 180, 360, '#6F7F8E', 5)
        line(21, 24, 21, 30, '#6F7F8E', 5)
        el(29, 37, 35, 43, '#E6EDF3')

    elif icon_name == 'chat':
        rr(6, 10, 49, 41, 8, blue)
        pg([(14, 39), (15, 53), (29, 40)], blue)
        for i in range(3):
            el(16 + i * 9, 23, 21 + i * 9, 28, white)

    elif icon_name == 'window':
        rr(7, 10, 57, 54, 4, '#F4F6F8', outline=silver_d, width=1.5)
        rr(7, 10, 57, 19, 3, blue)
        for i in range(3):
            el(11 + i * 5, 13, 14 + i * 5, 16, white)

    elif icon_name == 'folder':
        pg([(6, 16), (26, 16), (32, 22), (58, 22), (58, 52), (6, 52)],
           '#E8B44A', outline='#C7922E', width=1.5)
        rr(6, 26, 58, 52, 3, '#F2C96B')

    else:
        rr(8, 8, 56, 56, 6, blue_l)
        el(24, 24, 40, 40, white)


def make_icon(icon_name, size=44):
    """生成并缓存图标（返回 ImageTk.PhotoImage）。"""
    key = (icon_name, int(size))
    cached = ICON_CACHE.get(key)
    if cached is not None:
        return cached
    S = 4
    img = Image.new('RGBA', (64 * S, 64 * S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    _draw_icon(icon_name, d, S, size)
    img = img.resize((max(1, int(size)), max(1, int(size))), Image.LANCZOS)
    photo = ImageTk.PhotoImage(img)
    ICON_CACHE[key] = photo
    ICON_IMAGES[key] = img.copy()
    try:
        _ICON_IMAGE_BY_TKNAME[str(photo)] = img.copy()
    except Exception:
        pass
    return photo


class HoverButton(tk.Label):
    """基于 Label 的扁平按钮，跨平台保持一致的配色（不依赖系统主题）。"""

    def __init__(self, parent, text='', command=None, icon=None, icon_size=22,
                 bg=C_WHITE, hover_bg=C_HOVER, fg=C_TEXT, font=None,
                 padx=8, pady=4, compound='left', border_color=None,
                 width=None, anchor='center', height=None):
        self._command = command
        self._bg = bg
        self._hover_bg = hover_bg
        self._enabled = True
        image = make_icon(icon, icon_size) if isinstance(icon, str) else icon
        self._img = image
        opts = dict(text=text, bg=bg, fg=fg, font=font or FONTS.get('text'),
                    padx=padx, pady=pady, cursor='hand2', bd=0,
                    compound=compound if image is not None else 'none',
                    anchor=anchor, highlightthickness=0)
        if image is not None:
            opts['image'] = image
        if border_color:
            opts['highlightthickness'] = 1
            opts['highlightbackground'] = border_color
            opts['highlightcolor'] = border_color
        if width is not None:
            opts['width'] = width
        if height is not None:
            opts['height'] = height
        super().__init__(parent, **opts)
        self.bind('<Enter>', self._on_enter)
        self.bind('<Leave>', self._on_leave)
        self.bind('<Button-1>', self._on_click)

    def _on_enter(self, _event=None):
        if self._enabled:
            self.configure(bg=self._hover_bg)

    def _on_leave(self, _event=None):
        self.configure(bg=self._bg)

    def _on_click(self, _event=None):
        if self._enabled and self._command is not None:
            self._command()

    def set_bg(self, bg, hover_bg=None):
        self._bg = bg
        if hover_bg is not None:
            self._hover_bg = hover_bg
        self.configure(bg=bg)

    def set_enabled(self, enabled):
        self._enabled = enabled
        self.configure(cursor='hand2' if enabled else 'arrow',
                       fg=C_TEXT if enabled else '#B5B5B5')


class WindowButton(tk.Label):
    """标题栏的最小化/最大化/关闭按钮（支持悬停换图）。"""

    def __init__(self, parent, icon, command, hover_bg='#E5E5E5',
                 icon_hover=None, size=28):
        self._normal_img = make_icon(icon, 16)
        self._hover_img = make_icon(icon_hover, 16) if icon_hover else self._normal_img
        self._command = command
        self._hover_bg = hover_bg
        super().__init__(parent, image=self._normal_img, bg=C_WHITE, bd=0,
                         padx=8, pady=5, cursor='hand2')
        self.bind('<Enter>', self._on_enter)
        self.bind('<Leave>', self._on_leave)
        self.bind('<Button-1>', lambda e: self._command())

    def _on_enter(self, _e=None):
        self.configure(bg=self._hover_bg, image=self._hover_img)

    def _on_leave(self, _e=None):
        self.configure(bg=C_WHITE, image=self._normal_img)

    def set_icon(self, icon):
        self._normal_img = make_icon(icon, 16)
        self._hover_img = self._normal_img
        self.configure(image=self._normal_img)


class SwitchCanvas(tk.Canvas):
    """小开关（自动连接）。"""

    def __init__(self, parent, on=True, command=None, bg=C_WHITE):
        super().__init__(parent, width=34, height=18, bg=bg,
                         highlightthickness=0, bd=0, cursor='hand2')
        self._on = on
        self._command = command
        self._bg = bg
        self.bind('<Button-1>', self._toggle)
        self._draw()

    def _draw(self):
        self.delete('all')
        track = '#45A9E8' if self._on else '#C4C9CE'
        # 圆角胶囊
        self.create_oval(1, 2, 15, 16, fill=track, outline='')
        self.create_oval(19, 2, 33, 16, fill=track, outline='')
        self.create_rectangle(8, 2, 26, 16, fill=track, outline='')
        cx = 25 if self._on else 9
        self.create_oval(cx - 7, 1, cx + 7, 17, fill='#F2F2F2', outline='#9AA0A6')
        self.create_oval(cx - 6, 2, cx + 6, 16, fill='white', outline='')

    def _toggle(self, _e=None):
        self._on = not self._on
        self._draw()
        if self._command:
            self._command(self._on)

    def set(self, on):
        self._on = bool(on)
        self._draw()


class QuickCell(tk.Frame):
    """右侧快捷功能区中的单元格。"""

    def __init__(self, parent, app, text, icon, command, arrow=False,
                 switch=False, switch_on=True, icon_size=24, font=None,
                 fg=C_TEXT):
        super().__init__(parent, bg=C_WHITE, height=54, cursor='hand2')
        self.pack_propagate(False)
        self.app = app
        self._command = command
        self._bg = C_WHITE
        self._hover_bg = C_HOVER
        img = make_icon(icon, icon_size)
        self._img = img
        self.icon_label = tk.Label(self, image=img, bg=C_WHITE, bd=0)
        self.icon_label.pack(side='left', padx=(10, 7))
        self.text_label = tk.Label(self, text=text, bg=C_WHITE, fg=fg,
                                   font=font or FONTS.get('tool'), anchor='w')
        self.text_label.pack(side='left')
        self.arrow_label = None
        if arrow:
            self.arrow_label = tk.Label(self, text='▼', bg=C_WHITE, fg='#8A8F96',
                                        font=FONTS.get('small'))
            self.arrow_label.pack(side='right', padx=(2, 6))
        self.switch = None
        if switch:
            self.switch = SwitchCanvas(self, on=switch_on, bg=C_WHITE,
                                       command=self._on_switch)
            self.switch.pack(side='right', padx=(4, 10))
        for w in (self, self.icon_label, self.text_label):
            w.bind('<Enter>', self._enter)
            w.bind('<Leave>', self._leave)
            w.bind('<Button-1>', self._click)
        if self.arrow_label:
            self.arrow_label.bind('<Enter>', self._enter)
            self.arrow_label.bind('<Leave>', self._leave)
            self.arrow_label.bind('<Button-1>', self._click)

    def _set_bg(self, color):
        self.configure(bg=color)
        for w in (self.icon_label, self.text_label, self.arrow_label):
            if w is not None:
                w.configure(bg=color)
        if self.switch is not None:
            self.switch.configure(bg=color)

    def _enter(self, _e=None):
        self._set_bg(self._hover_bg)

    def _leave(self, _e=None):
        self._set_bg(self._bg)

    def _click(self, _e=None):
        if self._command:
            self._command()

    def _on_switch(self, on):
        if self.app is not None:
            self.app.on_auto_connect_switch(on)


class MiniSlider(tk.Canvas):
    """音量滑块（装饰性，还原原版界面）。"""

    def __init__(self, parent, value=0.6, bg=C_WHITE):
        super().__init__(parent, width=40, height=26, bg=bg, highlightthickness=0, bd=0)
        self._value = value
        self._bg = bg
        self.bind('<Configure>', lambda e: self._draw())
        self.bind('<Button-1>', self._set_from_event)
        self.bind('<B1-Motion>', self._set_from_event)

    def _set_from_event(self, event):
        w = max(1, self.winfo_width())
        self._value = min(1.0, max(0.0, (event.x - 8) / max(1, w - 16)))
        self._draw()

    def _draw(self):
        self.delete('all')
        w = max(20, self.winfo_width())
        y = 12
        x0, x1 = 8, w - 8
        # 轨道
        for yy, col in ((y - 1, '#C8CDD2'), (y + 3, '#F4F5F6')):
            self.create_line(x0, yy, x1, yy, fill=col, width=4, capstyle='round')
        # 已填充部分
        xv = x0 + (x1 - x0) * self._value
        self.create_line(x0, y + 1, xv, y + 1, fill='#3FA9E3', width=5,
                         capstyle='round')
        # 白色滑块
        self.create_oval(xv - 8, y - 7, xv + 8, y + 9, fill='#D0D4D8', outline='')
        self.create_oval(xv - 7, y - 8, xv + 7, y + 8, fill='#FFFFFF',
                         outline='#B7BDC4')


class CheckBox(tk.Frame):
    """自绘复选框，避免系统主题差异。"""

    def __init__(self, parent, app, text, variable=None, font=None,
                 bg=C_WHITE):
        super().__init__(parent, bg=bg, cursor='hand2')
        self.app = app
        self.variable = variable if variable is not None else tk.BooleanVar(value=False)
        self._bg = bg
        self.box = tk.Canvas(self, width=18, height=18, bg=bg,
                             highlightthickness=0, bd=0, cursor='hand2')
        self.box.pack(side='left', padx=(0, 8))
        self.label = tk.Label(self, text=text, bg=bg, fg=C_TEXT,
                              font=font or FONTS.get('body'))
        self.label.pack(side='left')
        self.box.bind('<Button-1>', self._toggle)
        self.label.bind('<Button-1>', self._toggle)
        self._draw()

    def _toggle(self, _e=None):
        self.variable.set(not self.variable.get())
        self._draw()

    def _draw(self):
        self.box.delete('all')
        self.box.create_rectangle(2, 2, 16, 16, outline='#8FA0B2', fill='white')
        if self.variable.get():
            self.box.create_line(5, 9, 8, 12, width=2, fill=C_BLUE_DARK)
            self.box.create_line(8, 12, 14, 5, width=2, fill=C_BLUE_DARK)


class DropdownMenu(tk.Toplevel):
    """仿原版的下拉菜单（图标 + 标题 + 说明）。"""

    def __init__(self, app, x, y, items, width=270):
        super().__init__(app.root)
        self.app = app
        self.overrideredirect(True)
        self.configure(bg='#A9B2BC')
        self._closed = False
        self._images = []
        outer = tk.Frame(self, bg='#A9B2BC', padx=1, pady=1)
        outer.pack(fill='both', expand=True)
        self.inner = tk.Frame(outer, bg='white')
        self.inner.pack(fill='both', expand=True)
        for item in items:
            if item == '-':
                sep = tk.Frame(self.inner, bg='#E4E7EA', height=1)
                sep.pack(fill='x', padx=6, pady=5)
                continue
            title = item.get('title', '')
            desc = item.get('desc', '')
            icon = item.get('icon')
            cb = item.get('command')
            row = tk.Frame(self.inner, bg='white', cursor='hand2')
            row.pack(fill='x', padx=4, pady=1)
            img = make_icon(icon, 28) if icon else None
            if img is not None:
                self._images.append(img)
            lab_icon = tk.Label(row, image=img, bg='white', width=34, height=34)
            lab_icon.pack(side='left', padx=(4, 2), pady=3)
            text_box = tk.Frame(row, bg='white')
            text_box.pack(side='left', fill='x', expand=True, padx=(2, 6), pady=3)
            lab_title = tk.Label(text_box, text=title, bg='white', fg='#1F5FA8',
                                 font=FONTS.get('body_b'), anchor='w')
            lab_title.pack(fill='x')
            lab_desc = None
            if desc:
                lab_desc = tk.Label(text_box, text=desc, bg='white', fg='#777777',
                                    font=FONTS.get('small'), anchor='w')
                lab_desc.pack(fill='x')
            widgets = [row, lab_icon, text_box, lab_title]
            if lab_desc is not None:
                widgets.append(lab_desc)

            def on_enter(_e, ws=widgets):
                for w in ws:
                    w.configure(bg='#E8F4FE')

            def on_leave(_e, ws=widgets):
                for w in ws:
                    w.configure(bg='white')

            def on_click(_e, f=cb):
                self.close()
                if f is not None:
                    try:
                        f()
                    except Exception:
                        logger.error('[界面] 菜单命令执行失败：%s', _traceback.format_exc())

            for w in widgets:
                w.bind('<Enter>', on_enter)
                w.bind('<Leave>', on_leave)
                w.bind('<Button-1>', on_click)
        self.update_idletasks()
        sw = self.winfo_screenwidth()
        sh = self.winfo_screenheight()
        w = max(width, self.winfo_reqwidth())
        h = self.winfo_reqheight()
        x = max(0, min(int(x), sw - w - 8))
        y = max(0, min(int(y), sh - h - 8))
        self.geometry(f'{w}x{h}+{x}+{y}')
        self.bind('<Escape>', lambda e: self.close())
        self._bind_ids = []
        self._bind_installed = False
        # 延后安装“点击外部关闭”的根窗口绑定，避免当前这次打开菜单的点击把菜单立即关掉。
        self.after(70, self._install_root_binds)
        self.after(10, self._focus)

    def _install_root_binds(self):
        if self._closed:
            return
        try:
            self._bind_ids.append((self.app.root, self.app.root.bind(
                '<Button-1>', self._root_click, add='+')))
            self._bind_ids.append((self.app.root, self.app.root.bind(
                '<Escape>', lambda e: self.close(), add='+')))
            self._bind_installed = True
        except Exception:
            pass

    def _focus(self):
        try:
            self.lift()
            self.focus_force()
        except Exception:
            pass

    def _root_click(self, event):
        w = event.widget
        while w is not None:
            if w is self:
                return
            w = getattr(w, 'master', None)
        self.close()

    def close(self):
        if self._closed:
            return
        self._closed = True
        if self._bind_ids:
            try:
                self.app.root.unbind('<Button-1>', self._bind_ids[0][1])
            except Exception:
                pass
        if len(self._bind_ids) > 1:
            try:
                self.app.root.unbind('<Escape>', self._bind_ids[1][1])
            except Exception:
                pass
        self._bind_ids = []
        try:
            self.destroy()
        except Exception:
            pass
        if getattr(self.app, 'dropdown', None) is self:
            self.app.dropdown = None


class ToolButton(tk.Frame):
    """顶部工具栏按钮。菜单型按钮点击弹出下拉；其余点击执行主操作。"""

    def __init__(self, parent, app, spec, width=84, height=80):
        super().__init__(parent, bg=C_TOOLBAR, width=width, height=height,
                         cursor='hand2')
        self.pack_propagate(False)
        self.app = app
        self.spec = spec
        self._bg = C_TOOLBAR
        self._hover_bg = '#E7F2FC'
        self._active = False
        self._locked = False
        self._width = width
        self.icon_label = tk.Label(self, image=make_icon(spec['icon'], 44),
                                   bg=C_TOOLBAR, bd=0)
        self.icon_label.pack(side='top', pady=(7, 1))
        self.text_label = tk.Label(self, text=spec['text'], bg=C_TOOLBAR,
                                   fg='#1F1F1F', font=FONTS.get('tool'))
        self.text_label.pack(side='top')
        self.arrow_label = None
        if spec.get('menu'):
            self.arrow_label = tk.Label(self, text='▼', bg=C_TOOLBAR,
                                        fg='#8A8F96', font=FONTS.get('small'))
            self.arrow_label.pack(side='top')
            self.arrow_label.bind('<Button-1>', self._arrow_click)
            self.arrow_label.bind('<Enter>', self._enter)
            self.arrow_label.bind('<Leave>', self._leave)
        for w in (self, self.icon_label, self.text_label):
            w.bind('<Enter>', self._enter)
            w.bind('<Leave>', self._leave)
            w.bind('<Button-1>', self._click)

    def _set_bg(self, color):
        self.configure(bg=color)
        for w in (self.icon_label, self.text_label, self.arrow_label):
            if w is not None:
                w.configure(bg=color)

    def _enter(self, _e=None):
        if not self._active:
            self._set_bg(self._hover_bg)

    def _leave(self, _e=None):
        self._set_bg('#DDEEFB' if self._active else self._bg)

    def set_active(self, active):
        self._active = bool(active)
        self._set_bg('#DDEEFB' if self._active else self._bg)

    def set_locked(self, locked):
        self._locked = bool(locked)
        try:
            self.text_label.configure(fg='#9AA0A6' if self._locked else '#1F1F1F')
        except Exception:
            pass

    def _click(self, _e=None):
        self.app.on_tool_click(self.spec, False)

    def _arrow_click(self, _e=None):
        self.app.on_tool_click(self.spec, True)
        return 'break'

    def anchor_bottom_left(self):
        return self.winfo_rootx(), self.winfo_rooty() + self.winfo_height() + 2


class StudentCanvas(tk.Canvas):
    """学生列表：图标卡片视图 / 详细信息视图，支持多选与滚动。"""

    CARD_W = 104
    CARD_H = 106
    GAP = 10

    def __init__(self, parent, app):
        super().__init__(parent, bg='white', highlightthickness=0, bd=0)
        self.app = app
        self.items = []
        self.selected = set()
        self.mode = 'icon'
        self.offset = 0
        self.hit = []
        self.hover_sip = None
        self._avatar = make_icon('avatar', 56)
        self._empty_icon = make_icon('avatar_small', 76)
        self._last_click_index = None
        self._max_scroll = 0
        self.bind('<Configure>', self._on_configure)
        self.bind('<Button-1>', self._on_click)
        self.bind('<Double-Button-1>', self._on_double)
        self.bind('<Button-3>', self._on_right)
        if IS_MAC:
            self.bind('<Button-2>', self._on_right)
        self.bind('<Motion>', self._on_motion)
        self.bind('<Leave>', self._on_leave)
        self.bind('<MouseWheel>', self._on_wheel)
        self.bind('<Button-4>', lambda e: self._scroll(-1))
        self.bind('<Button-5>', lambda e: self._scroll(1))

    def set_data(self, items, selected):
        self.items = items
        self.selected = selected
        if self.hover_sip and self.hover_sip not in {s for s, _, _ in items}:
            self.hover_sip = None
        self._draw()

    def set_mode(self, mode):
        self.mode = mode
        self.offset = 0
        self._draw()

    def _on_configure(self, _e=None):
        self._draw()

    def _visible_size(self):
        w = self.winfo_width()
        h = self.winfo_height()
        if w <= 1:
            w = 600
        if h <= 1:
            h = 400
        return w, h

    def _draw(self):
        self.delete('all')
        self.hit = []
        w, h = self._visible_size()
        if self.mode == 'icon':
            self._draw_icon_mode(w, h)
        else:
            self._draw_list_mode(w, h)

    def _draw_icon_mode(self, w, h):
        if not self.items:
            self._draw_empty(w, h)
            return
        pad = 16
        cols = max(1, int((w - 2 * pad + self.GAP) // (self.CARD_W + self.GAP)))
        rows = (len(self.items) + cols - 1) // cols
        content_h = rows * (self.CARD_H + self.GAP) + pad * 2
        self._max_scroll = max(0, content_h - h)
        self.offset = min(self.offset, self._max_scroll)
        y0 = pad - self.offset
        for idx, (sip, st, info) in enumerate(self.items):
            r, c = divmod(idx, cols)
            x = pad + c * (self.CARD_W + self.GAP)
            y = y0 + r * (self.CARD_H + self.GAP)
            if y + self.CARD_H < 0 or y > h:
                continue
            selected = sip in self.selected
            hovered = (sip == self.hover_sip)
            if selected:
                fill, outline, lw = '#DCEBFA', C_BLUE, 2
            elif hovered:
                fill, outline, lw = '#F3F9FE', '#9ECBF2', 1
            else:
                fill, outline, lw = '#FFFFFF', '#E7E7E7', 1
            draw_round_rect(self, x, y, x + self.CARD_W, y + self.CARD_H,
                            8, fill=fill, outline=outline, width=lw)
            self.create_image(x + self.CARD_W / 2, y + 32,
                              image=self._avatar)
            # 五颗星（原版学生卡片中的蓝色星级）
            star_y = y + 68
            for i in range(5):
                cx = x + self.CARD_W / 2 - 18 + i * 9
                self.create_polygon(
                    _star_points(cx, star_y, 4.1, 1.8), fill='#6DB3EA',
                    outline='')
            name = info.get('name') or sip
            if len(name) > 12:
                name = name[:11] + '…'
            self.create_text(x + self.CARD_W / 2, y + 82, text=name,
                             font=FONTS.get('tool'), fill=C_TEXT, anchor='n')
            self.hit.append((x, y, self.CARD_W, self.CARD_H, sip, idx))

    def _draw_list_mode(self, w, h):
        header_h = 30
        self.create_rectangle(0, 0, w, header_h, fill='#EDF4FC', outline='')
        self.create_line(0, header_h, w, header_h, fill='#D3E1F0')
        # 列位置（自适应宽度）
        usable = max(500, w - 20)
        col_x = [10, 34, 34 + int(usable * 0.22),
                 34 + int(usable * 0.44), 34 + int(usable * 0.61),
                 34 + int(usable * 0.80)]
        headers = ['名称', 'IP 地址', '系统类型', '网络利用率', '电池电量']
        for x, text in zip(col_x[1:], headers):
            self.create_text(x, header_h / 2, text=text, anchor='w',
                             font=FONTS.get('small_b'), fill='#333333')
        # 策略分组行
        y = header_h - self.offset
        group_h = 44
        self.create_rectangle(0, y, w, y + group_h, fill='#FBFBFB', outline='')
        self.create_line(0, y + group_h, w, y + group_h, fill='#EEF0F2')
        self.create_text(col_x[0] + 4, y + 12, text='正在使用的策略',
                         anchor='w', font=FONTS.get('small'), fill='#666666')
        self.create_text(col_x[0] + 4, y + 30, text='全部开放',
                         anchor='w', font=FONTS.get('small'), fill=C_BLUE)
        y += group_h
        row_h = 30
        content_h = header_h + group_h + len(self.items) * row_h + 20
        self._max_scroll = max(0, content_h - h)
        self.offset = min(self.offset, self._max_scroll)
        if not self.items:
            self.create_text(w / 2, y + 90, text='暂无学生连接',
                             font=FONTS.get('heading'), fill='#9AA0A6')
            self.create_text(w / 2, y + 118,
                             text='学生端登录后会自动出现在此列表',
                             font=FONTS.get('text'), fill='#A9AEB3')
            return
        for idx, (sip, st, info) in enumerate(self.items):
            top = y + idx * row_h
            if top + row_h < header_h:
                continue
            if top > h:
                break
            selected = sip in self.selected
            if selected:
                self.create_rectangle(0, top, w, top + row_h,
                                      fill='#E3F1FD', outline='')
            elif idx % 2 == 1:
                self.create_rectangle(0, top, w, top + row_h,
                                      fill='#F8FAFD', outline='')
            # 复选框
            bx, by = col_x[0] + 3, top + 7
            self.create_rectangle(bx, by, bx + 13, by + 13, fill='white',
                                  outline='#93A3B4')
            if selected:
                self.create_line(bx + 3, by + 7, bx + 6, by + 10,
                                 fill=C_BLUE_DARK, width=2)
                self.create_line(bx + 6, by + 10, bx + 11, by + 4,
                                 fill=C_BLUE_DARK, width=2)
            name = info.get('name') or sip
            os_name = info.get('os') or '—'
            values = [name, sip, os_name, '—', '—']
            for x, text in zip(col_x[1:], values):
                self.create_text(x, top + row_h / 2, text=str(text), anchor='w',
                                 font=FONTS.get('text'), fill=C_TEXT)
            self.hit.append((0, top, w, row_h, sip, idx))

    def _draw_empty(self, w, h):
        self._max_scroll = 0
        cy = max(140, h * 0.34)
        self.create_image(w / 2, cy, image=self._empty_icon)
        self.create_text(w / 2, cy + 62, text='暂无学生连接',
                         font=FONTS.get('heading'), fill='#8B949E')
        self.create_text(w / 2, cy + 90,
                         text='请确保学生端与教师端处于同一网络，等待学生端自动登录',
                         font=FONTS.get('text'), fill='#A2A9B0')
        self.create_text(w / 2, cy + 112,
                         text='学生登录后会自动出现在此列表',
                         font=FONTS.get('small'), fill='#B4B9BF')

    def _xy_index(self, x, y):
        for rx, ry, rw, rh, sip, idx in self.hit:
            if rx <= x <= rx + rw and ry <= y <= ry + rh:
                return sip, idx
        return None, None

    def _on_click(self, event):
        sip, idx = self._xy_index(event.x, event.y)
        if sip is None:
            self.app.set_selection(set())
            self._last_click_index = None
            return
        state = event.state
        shift = bool(state & 0x1)
        toggle = bool(state & (0x4 | 0x8 | 0x10))
        current = set(self.app.selected)
        if shift and self._last_click_index is not None:
            sips = [s for s, _, _ in self.items]
            a, b = sorted((self._last_click_index, idx))
            current.update(sips[a:b + 1])
            self.app.set_selection(current)
        elif toggle:
            if sip in current:
                current.discard(sip)
            else:
                current.add(sip)
            self.app.set_selection(current)
            self._last_click_index = idx
        else:
            self.app.set_selection({sip})
            self._last_click_index = idx

    def _on_double(self, event):
        sip, idx = self._xy_index(event.x, event.y)
        if sip is not None:
            self.app.open_monitor_for([sip])

    def _on_right(self, event):
        sip, idx = self._xy_index(event.x, event.y)
        if sip is not None:
            if sip not in self.app.selected:
                self.app.set_selection({sip})
            self.app.show_student_menu(sip, event.x_root, event.y_root)

    def _on_motion(self, event):
        sip, _ = self._xy_index(event.x, event.y)
        if sip != self.hover_sip:
            self.hover_sip = sip
            if self.mode == 'icon':
                self._draw()

    def _on_leave(self, _e=None):
        if self.hover_sip is not None:
            self.hover_sip = None
            if self.mode == 'icon':
                self._draw()

    def _on_wheel(self, event):
        delta = -1 if event.delta > 0 else 1
        self._scroll(delta)

    def _scroll(self, direction):
        step = 48
        new_offset = self.offset + direction * step
        new_offset = max(0, min(self._max_scroll, new_offset))
        if new_offset != self.offset:
            self.offset = new_offset
            self._draw()


class OfficialDialog(tk.Toplevel):
    """仿原版教师端的提示对话框（白色内容区 + 灰色按钮栏）。"""

    def __init__(self, parent, message, kind='error', buttons=('确定',),
                 default=None):
        super().__init__(parent)
        self.withdraw()
        self.overrideredirect(True)
        self.result = default
        self._button_widgets = {}
        self.configure(bg='#C6CBD1')
        outer = tk.Frame(self, bg='#C6CBD1', padx=1, pady=1)
        outer.pack(fill='both', expand=True)
        body = tk.Frame(outer, bg='white')
        body.pack(fill='both', expand=True)
        # 标题栏
        titlebar = tk.Frame(body, bg='white', height=34)
        titlebar.pack(fill='x')
        titlebar.pack_propagate(False)
        tk.Label(titlebar, text=APP_TITLE, bg='white', fg='#333333',
                 font=FONTS.get('small')).pack(side='left', padx=(14, 0))
        close_lbl = tk.Label(titlebar, text='×', bg='white', fg='#777777',
                             font=FONTS.get('text'), padx=12, cursor='hand2')
        close_lbl.pack(side='right', padx=(0, 4))
        close_lbl.bind('<Button-1>', lambda e: self._close())
        # 内容区
        content = tk.Frame(body, bg='white')
        content.pack(fill='both', expand=True, padx=22, pady=(4, 20))
        icon_name = {'error': 'error', 'info': 'info',
                     'question': 'question'}.get(kind, 'info')
        icon = make_icon(icon_name, 38)
        self._icon = icon
        icon_lbl = tk.Label(content, image=icon, bg='white')
        icon_lbl.pack(side='left', anchor='n', padx=(2, 12), pady=2)
        text = message
        msg = tk.Label(content, text=text, bg='white', fg='#222222',
                       font=FONTS.get('body'), justify='left', anchor='w',
                       wraplength=430)
        msg.pack(side='left', fill='x', expand=True)
        # 按钮栏
        footer = tk.Frame(body, bg='#F0F0F0', height=58)
        footer.pack(fill='x')
        footer.pack_propagate(False)
        btn_row = tk.Frame(footer, bg='#F0F0F0')
        btn_row.pack(side='right', padx=16, pady=12)
        for i, label in enumerate(buttons):
            is_default = (label == '确定' or i == 0)
            lbl = HoverButton(btn_row, text=label, font=FONTS.get('body'),
                              bg='white', hover_bg='#EAF4FD', fg='#222222',
                              padx=20, pady=4, border_color='#7AA7D4',
                              command=lambda l=label: self._choose(l))
            lbl.pack(side='left', padx=(6, 0))
            self._button_widgets[label] = lbl
        self.bind('<Return>', lambda e: self._choose(buttons[0]))
        self.bind('<Escape>', lambda e: self._choose(buttons[-1]))
        # 居中并显示
        self.update_idletasks()
        w = max(360, min(540, self.winfo_reqwidth()))
        # 重新计算换行宽度
        msg.configure(wraplength=max(220, w - 120))
        self.update_idletasks()
        h = body.winfo_reqheight() + 2
        root = parent.winfo_toplevel() if parent is not None else self
        try:
            rx, ry = root.winfo_rootx(), root.winfo_rooty()
            rw, rh = root.winfo_width(), root.winfo_height()
            if rw <= 1:
                rw, rh = self.winfo_screenwidth(), self.winfo_screenheight()
            x = rx + (rw - w) // 2
            y = ry + (rh - h) // 2
        except Exception:
            x, y = 200, 200
        x = max(20, min(x, self.winfo_screenwidth() - w - 20))
        y = max(20, min(y, self.winfo_screenheight() - h - 40))
        self.geometry(f'{w}x{h}+{x}+{y}')
        self.deiconify()
        try:
            self.transient(root)
            self.lift()
            self.grab_set()
            self.focus_force()
        except Exception:
            pass

    def _choose(self, label):
        self.result = label
        self._close()

    def _close(self):
        try:
            self.grab_release()
        except Exception:
            pass
        try:
            self.destroy()
        except Exception:
            pass

    @classmethod
    def alert(cls, parent, message, kind='error'):
        dlg = cls(parent, message, kind=kind, buttons=('确定',))
        parent.wait_window(dlg)

    @classmethod
    def confirm(cls, parent, message, kind='question'):
        dlg = cls(parent, message, kind=kind, buttons=('确定', '取消'),
                  default='取消')
        parent.wait_window(dlg)
        return dlg.result == '确定'


class GuiLogHandler(logging.Handler):
    """把 logging 日志转发给 Tk 主线程消费的队列。"""

    def __init__(self, q):
        super().__init__(level=logging.INFO)
        self.q = q
        self.setFormatter(logging.Formatter('%(message)s'))

    def emit(self, record):
        try:
            msg = record.getMessage()
            self.q.put(('log', record.levelno, msg))
        except Exception:
            pass


class QueueStream:
    """把 print() 输出重定向进 GUI 事件面板。"""

    def __init__(self, q, name='out'):
        self.q = q
        self.name = name
        self.encoding = 'utf-8'
        self.errors = 'replace'
        self._buf = ''
        self._lock = threading.Lock()

    def write(self, text):
        if not text:
            return 0
        try:
            with self._lock:
                self._buf += str(text)
                while '\n' in self._buf:
                    line, self._buf = self._buf.split('\n', 1)
                    line = line.rstrip('\r')
                    if line.strip():
                        self.q.put(('out', line))
        except Exception:
            pass
        return len(text)

    def flush(self):
        pass

    def isatty(self):
        return False


TOOLBAR_SPECS = [
    dict(key='broadcast', text='屏幕广播', icon='screen_broadcast', action='broadcast'),
    dict(key='voice', text='语音广播', icon='voice', action='voice'),
    dict(key='student_demo', text='学生演示', icon='student_demo', action='student_demo',
         menu=True),
    dict(key='cinema', text='网络影院', icon='cinema', action='cinema'),
    dict(key='video_live', text='视频直播', icon='video_live', action='video_live'),
    dict(key='whiteboard', text='共享白板', icon='whiteboard', action='whiteboard'),
    dict(key='monitor', text='监控', icon='monitor', action='monitor', menu=True),
    dict(key='remote', text='远程命令', icon='remote', action='remote', menu=True),
    dict(key='discuss', text='讨论', icon='discuss', action='discuss', menu=True),
    dict(key='groups', text='分组教学', icon='groups', action='groups', menu=True),
    dict(key='exam', text='考试', icon='exam', action='menu', menu=True),
    dict(key='survey', text='调查', icon='survey', action='menu', menu=True),
    dict(key='quiz', text='抢答竞赛', icon='quiz', action='menu', menu=True),
    dict(key='distribute', text='文件分发', icon='distribute', action='menu', menu=True),
    dict(key='collect', text='文件收集', icon='collect', action='menu', menu=True),
]


class TeacherGui:
    def __init__(self, root, demo=False):
        self.root = root
        self.demo = demo
        self.closing = False
        self.selected = set()
        self.students_snapshot = []
        self.snapshot_sig = None
        self.sidebar_visible = True
        self.maximized = False
        self._pending_borderless = False
        self.mode = 'main'
        self.view_mode = 'icon'
        self.auto_connect = True
        self.unread_messages = 0
        self.message_log = []
        self.dropdown = None
        self.monitor_window = None
        self.remote_window = None
        self.chat_window = None
        self.group_window = None
        self.settings_window = None
        self.help_window = None
        self.response_window = None
        self.response_server = None
        self.activation_window = None
        self.exam_window = None
        self.exam_editor_window = None
        self.activation_manager = ActivationManager()
        self.activation_queue = queue.Queue()
        self._activation_poll_id = None
        self._activation_refreshing = False
        self._startup_gated = True
        self._main_revealed = False
        # 可在设置中调整的黑屏参数
        self.lock_input = True
        self.blackscreen_timeout = 10
        self.blackscreen_text = ''
        # 白板状态
        self.wb_tool = 'pen'
        self.wb_color = '#111111'
        self.wb_width = 2
        self.wb_sharing = False
        self._wb_current = None
        self._wb_start = None
        self._wb_preview = None
        self._wb_hint_id = None
        self._wb_drag = False

        self._setup_window()
        self._build_ui()
        self._setup_logging_bridge()
        self._start_engine()
        self._show_initial_state()
        self._start_activation_verify()
        self._apply_activation_state()
        self._poll_activation_ui()
        self.open_activation_window(startup_gate=True)
        self._poll_loop()

    # -------------------- 窗口 --------------------
    def _setup_window(self):
        root = self.root
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        w = min(1380, max(980, sw - 40))
        h = min(860, max(640, sh - 80))
        self.win_w, self.win_h = w, h
        self.tool_btn_width = max(64, min(88, (w - 14) // len(TOOLBAR_SPECS)))
        self.normal_geometry = f'{w}x{h}+{max(0, (sw - w) // 2)}+{max(0, (sh - h) // 2 - 16)}'
        root.withdraw()
        root.title(APP_TITLE)
        root.configure(bg=C_WHITE)
        root.geometry(self.normal_geometry)
        try:
            root.overrideredirect(True)
        except Exception:
            pass
        root.protocol('WM_DELETE_WINDOW', self.close)
        root.bind('<Control-q>', lambda e: self.close())
        root.bind('<F11>', lambda e: self.toggle_maximize())
        root.bind('<Map>', self._on_root_map)
        root.report_callback_exception = self._report_cb_exception

    def _report_cb_exception(self, exc, val, tb):
        try:
            text = ''.join(_traceback.format_exception(exc, val, tb))
            logger.error('[界面] 回调异常：%s', text)
        except Exception:
            pass

    def _bind_drag(self, widget):
        widget.bind('<ButtonPress-1>', self._drag_start)
        widget.bind('<B1-Motion>', self._drag_move)
        widget.bind('<Double-Button-1>', lambda e: self.toggle_maximize())

    def _drag_start(self, event):
        if self.maximized:
            return
        self._drag_x = event.x_root - self.root.winfo_x()
        self._drag_y = event.y_root - self.root.winfo_y()

    def _drag_move(self, event):
        if self.maximized:
            return
        x = event.x_root - self._drag_x
        y = event.y_root - self._drag_y
        self.root.geometry(f'+{x}+{y}')

    def _build_titlebar(self):
        root = self.root
        self.titlebar = tk.Frame(root, bg=C_WHITE, height=36)
        self.titlebar.pack(side='top', fill='x')
        self.titlebar.pack_propagate(False)
        left = tk.Frame(self.titlebar, bg=C_WHITE)
        left.pack(side='left', fill='y')
        self.title_icon = tk.Label(left, image=make_icon('title_app', 24),
                                   bg=C_WHITE, bd=0)
        self.title_icon.pack(side='left', padx=(10, 4))
        self.title_label = tk.Label(left, text=APP_TITLE, bg=C_WHITE,
                                    fg='#333333', font=FONTS.get('title'))
        self.title_label.pack(side='left')
        for w in (self.titlebar, left, self.title_icon, self.title_label):
            self._bind_drag(w)
        right = tk.Frame(self.titlebar, bg=C_WHITE)
        right.pack(side='right', padx=(0, 2))
        self.activation_label = tk.Label(right, text='未激活', bg=C_WHITE, fg='#B26A00',
                                         font=FONTS.get('small'), cursor='hand2')
        self.activation_label.pack(side='left', padx=(0, 10), pady=7)
        self.activation_label.bind('<Button-1>', lambda e: self.open_activation_window())
        pill = tk.Frame(right, bg='#DEDEDE', padx=2, pady=1)
        pill.pack(side='left', padx=(0, 8), pady=6)
        self.sidebar_btn = self._pill_button(pill, 'chevron', self.toggle_sidebar)
        self.settings_btn = self._pill_button(pill, 'gear', self.open_settings)
        self.help_btn = self._pill_button(pill, 'help', self.open_help)
        tk.Frame(right, bg='#DDDDDD', width=1, height=16).pack(side='left', padx=(0, 5))
        self.min_btn = WindowButton(right, 'win_min', self.minimize,
                                    hover_bg='#E5E5E5')
        self.min_btn.pack(side='left')
        self.max_btn = WindowButton(right, 'win_max', self.toggle_maximize,
                                    hover_bg='#E5E5E5')
        self.max_btn.pack(side='left')
        self.close_btn = WindowButton(right, 'win_close', self.close,
                                      hover_bg='#E81123', icon_hover='win_close_w')
        self.close_btn.pack(side='left', padx=(0, 2))

    def _pill_button(self, parent, icon, command):
        lbl = tk.Label(parent, image=make_icon(icon, 16), bg='#DEDEDE',
                       bd=0, padx=7, pady=2, cursor='hand2')
        lbl.pack(side='left')
        lbl.bind('<Enter>', lambda e: lbl.configure(bg='#C9CED3'))
        lbl.bind('<Leave>', lambda e: lbl.configure(bg='#DEDEDE'))
        lbl.bind('<Button-1>', lambda e: command())
        return lbl

    def _build_toolbar(self):
        self.toolbar = tk.Frame(self.root, bg=C_TOOLBAR, height=84)
        self.toolbar.pack(side='top', fill='x')
        self.toolbar.pack_propagate(False)
        self.tool_buttons = {}
        for spec in TOOLBAR_SPECS:
            btn = ToolButton(self.toolbar, self, spec,
                             width=self.tool_btn_width, height=82)
            btn.pack(side='left', padx=0, pady=1)
            self.tool_buttons[spec['key']] = btn
        tk.Frame(self.root, bg='#D7D7D7', height=1).pack(side='top', fill='x')

    def _build_ui(self):
        self._build_titlebar()
        self._build_toolbar()
        self.content = tk.Frame(self.root, bg=C_BG)
        self.content.pack(side='top', fill='both', expand=True)
        self.main_view = tk.Frame(self.content, bg=C_BG)
        self.whiteboard_view = tk.Frame(self.content, bg=C_BG)
        self._build_main_view()
        self._build_whiteboard()
        self.main_view.pack(fill='both', expand=True)

    # -------------------- 主界面 --------------------
    def _build_main_view(self):
        mv = self.main_view
        mv.grid_rowconfigure(0, weight=1)
        mv.grid_columnconfigure(0, weight=1)
        mv.grid_columnconfigure(1, minsize=342, weight=0)
        self.left_panel = tk.Frame(mv, bg=C_BG)
        self.left_panel.grid(row=0, column=0, sticky='nsew')
        self.sidebar = tk.Frame(mv, bg='#EFEFEF', width=342)
        self.sidebar.grid(row=0, column=1, sticky='nsew')
        self._build_left_panel()
        self._build_sidebar()

    def _build_left_panel(self):
        lp = self.left_panel
        header = tk.Frame(lp, bg=C_HEADER, height=38)
        header.pack(fill='x')
        header.pack_propagate(False)
        tab = tk.Frame(header, bg=C_WHITE)
        tab.pack(side='left', fill='y')
        tk.Label(tab, text='所有成员', bg=C_WHITE, fg='#2A6FB5',
                 font=FONTS.get('body_b'), padx=16).pack(expand=True, fill='y')
        self.plus_btn = HoverButton(header, text='+', font=FONTS.get('heading'),
                                    bg='#F7F7F7', hover_bg='#DFEEFC', fg='#555555',
                                    padx=7, pady=0, border_color='#C9CDD2',
                                    command=self.show_add_menu)
        self.plus_btn.pack(side='left', padx=8, pady=4)
        self.view_box = tk.Frame(header, bg='#F7F7F7', padx=2, pady=2)
        self.view_box.pack(side='right', padx=8, pady=6)
        self.view_icon_btn = HoverButton(self.view_box, text='图标', font=FONTS.get('small'),
                                         bg=C_BLUE_LIGHT, hover_bg='#CFE7FA', fg='#1F5FA8',
                                         padx=7, pady=1,
                                         command=lambda: self.set_view_mode('icon'))
        self.view_icon_btn.pack(side='left')
        self.view_list_btn = HoverButton(self.view_box, text='列表', font=FONTS.get('small'),
                                         bg='#F7F7F7', hover_bg='#E3F0FB', fg='#555555',
                                         padx=7, pady=1,
                                         command=lambda: self.set_view_mode('list'))
        self.view_list_btn.pack(side='left')
        body = tk.Frame(lp, bg=C_WHITE, highlightbackground='#D5D9DD',
                        highlightthickness=1)
        body.pack(fill='both', expand=True)
        self.student_canvas = StudentCanvas(body, self)
        self.student_canvas.pack(fill='both', expand=True)
        bar = tk.Frame(lp, bg='#F4F4F4', height=36)
        bar.pack(fill='x')
        bar.pack_propagate(False)
        self.left_status = tk.Label(bar, text='教师端就绪', bg='#F4F4F4',
                                    fg='#7A7F85', font=FONTS.get('small'))
        self.left_status.pack(side='left', padx=10)
        HoverButton(bar, text='配置 ▼', icon='gear', icon_size=15,
                    font=FONTS.get('small'), bg='#F4F4F4', hover_bg='#E4EEF8',
                    fg='#444444', padx=6, pady=2,
                    command=lambda: self.open_settings()).pack(side='right', padx=(2, 6), pady=4)
        HoverButton(bar, text='创建分组', icon='groups', icon_size=16,
                    font=FONTS.get('small'), bg='#F4F4F4', hover_bg='#E4EEF8',
                    fg='#444444', padx=6, pady=2,
                    command=self.open_groups).pack(side='right', pady=4)

    def _build_sidebar(self):
        side = self.sidebar
        inner = tk.Frame(side, bg='#EFEFEF')
        inner.pack(fill='both', expand=True, padx=10, pady=10)
        # 快捷功能区
        quick_outer = tk.Frame(inner, bg='#D5D8DC')
        quick_outer.pack(fill='x')
        quick = tk.Frame(quick_outer, bg='#D5D8DC')
        quick.pack(fill='both', expand=True, padx=1, pady=1)
        quick.grid_columnconfigure(0, weight=1, uniform='q')
        quick.grid_columnconfigure(1, weight=1, uniform='q')
        cells = [
            ('bs', '黑屏安静', 'blackscreen', self.action_blackscreen, False, False),
            ('unbs', '取消黑屏安静', 'unblackscreen', self.action_unlock, False, False),
            ('auto', '自动连接', 'autoconnect', None, False, True),
            ('manage', '管理班级', 'classmanage', None, True, False),
        ]
        self.quick_cells = {}
        for i, (key, text, icon, cmd, arrow, switch) in enumerate(cells):
            cell = QuickCell(quick, self, text, icon, cmd, arrow=arrow,
                             switch=switch, switch_on=self.auto_connect,
                             font=FONTS.get('body'))
            r, c = divmod(i, 2)
            cell.grid(row=r, column=c, sticky='nsew',
                      padx=(0, 1) if c == 0 else (1, 0),
                      pady=(0, 1) if r == 0 else (1, 0))
            self.quick_cells[key] = cell
        self.manage_cell = self.quick_cells['manage']
        # 事件 / 消息标签
        tabbar = tk.Frame(inner, bg='#EFEFEF')
        tabbar.pack(fill='x', pady=(10, 0))
        self.event_tab = self._make_tab(tabbar, 'event', '事件', 'window', True)
        self.msg_tab = self._make_tab(tabbar, 'msg', '消息', 'chat', False)
        self.event_tab.pack(side='left', fill='x', expand=True, padx=(0, 2))
        self.msg_tab.pack(side='left', fill='x', expand=True, padx=(2, 0))
        # 面板
        panel = tk.Frame(inner, bg=C_WHITE, highlightbackground='#D5D9DD',
                         highlightthickness=1)
        panel.pack(fill='both', expand=True)
        self.tab_container = tk.Frame(panel, bg=C_WHITE)
        self.tab_container.pack(fill='both', expand=True)
        self.tab_container.grid_rowconfigure(0, weight=1)
        self.tab_container.grid_columnconfigure(0, weight=1)
        self.event_frame, self.event_text = self._make_log_area(self.tab_container)
        self.msg_frame, self.msg_text = self._make_log_area(self.tab_container)
        self.event_frame.grid(row=0, column=0, sticky='nsew')
        self.msg_frame.grid(row=0, column=0, sticky='nsew')
        self.event_frame.tkraise()
        for text_widget in (self.event_text, self.msg_text):
            text_widget.tag_configure('info', foreground='#3D4349')
            text_widget.tag_configure('warn', foreground='#B0701A')
            text_widget.tag_configure('err', foreground='#C0392B')
            text_widget.tag_configure('debug', foreground='#9AA0A6')
            text_widget.tag_configure('out', foreground='#2B6CB0')
            text_widget.tag_configure('recv', foreground='#1F7A4D')
            text_widget.tag_configure('sent', foreground='#2B6CB0')
            text_widget.tag_configure('time', foreground='#9AA0A6')
        bottom = tk.Frame(panel, bg='#F3F3F3', height=40)
        bottom.pack(fill='x')
        bottom.pack_propagate(False)
        HoverButton(bottom, text='阻止', icon='stop', icon_size=20,
                    bg='#F3F3F3', hover_bg='#E4E9EE', fg='#444444',
                    font=FONTS.get('body'), padx=8, pady=3,
                    command=self.action_stop_all).pack(side='right', padx=6, pady=5)
        # 音量滑块（装饰）
        audio = tk.Frame(inner, bg=C_WHITE, highlightbackground='#D5D9DD',
                         highlightthickness=1)
        audio.pack(fill='x', pady=(8, 0))
        row1 = tk.Frame(audio, bg=C_WHITE)
        row1.pack(fill='x', padx=10, pady=(7, 1))
        tk.Label(row1, image=make_icon('mic', 26), bg=C_WHITE).pack(side='left')
        MiniSlider(row1, 0.58).pack(side='left', fill='x', expand=True, padx=(10, 4))
        row2 = tk.Frame(audio, bg=C_WHITE)
        row2.pack(fill='x', padx=10, pady=(1, 7))
        tk.Label(row2, image=make_icon('speaker', 26), bg=C_WHITE).pack(side='left')
        MiniSlider(row2, 0.92).pack(side='left', fill='x', expand=True, padx=(10, 4))
        # 底部状态
        footer = tk.Frame(inner, bg='#EFEFEF')
        footer.pack(fill='x', pady=(8, 0))
        tk.Label(footer, image=make_icon('clock', 16), bg='#EFEFEF').pack(side='left')
        self.clock_label = tk.Label(footer, text='00:00', bg='#EFEFEF',
                                    fg='#555555', font=FONTS.get('small'))
        self.clock_label.pack(side='left', padx=(4, 0))
        self.count_label = tk.Label(footer, text='00/00', bg='#EFEFEF',
                                    fg='#555555', font=FONTS.get('small'))
        self.count_label.pack(side='right')
        tk.Label(footer, image=make_icon('people', 16), bg='#EFEFEF').pack(side='right', padx=(0, 4))

    def _make_tab(self, parent, key, text, icon, active):
        bg = C_WHITE if active else '#EDEDED'
        frame = tk.Frame(parent, bg=bg, cursor='hand2',
                         highlightbackground='#D5D9DD', highlightthickness=1)
        img = make_icon(icon, 16)
        inner = tk.Frame(frame, bg=bg)
        inner.pack(padx=12, pady=5)
        icon_lbl = tk.Label(inner, image=img, bg=bg)
        icon_lbl.pack(side='left', padx=(0, 5))
        text_lbl = tk.Label(inner, text=text, bg=bg,
                            fg='#1F5FA8' if active else '#666666',
                            font=FONTS.get('body_b') if active else FONTS.get('body'))
        text_lbl.pack(side='left')
        widgets = [frame, inner, icon_lbl, text_lbl]
        for w in widgets:
            w.bind('<Button-1>', lambda e, k=key: self.switch_tab(k))
        setattr(self, f'_tab_{key}_widgets', widgets)
        setattr(self, f'_tab_{key}_text', text_lbl)
        setattr(self, f'_tab_{key}_keytext', text)
        return frame

    def _style_tabs(self):
        for key, active in (('event', self.current_tab == 'event'),
                            ('msg', self.current_tab == 'msg')):
            bg = C_WHITE if active else '#EDEDED'
            for w in getattr(self, f'_tab_{key}_widgets'):
                w.configure(bg=bg)
            lbl = getattr(self, f'_tab_{key}_text')
            lbl.configure(fg='#1F5FA8' if active else '#666666',
                          font=FONTS.get('body_b') if active else FONTS.get('body'))
            if key == 'msg':
                base = getattr(self, '_tab_msg_keytext')
                lbl.configure(text=base + (f' ({self.unread_messages})'
                                           if self.unread_messages else ''))

    def _make_log_area(self, parent):
        frame = tk.Frame(parent, bg=C_WHITE)
        text = tk.Text(frame, bd=0, highlightthickness=0, wrap='word',
                       width=1, height=1,
                       bg=C_WHITE, fg=C_TEXT, font=FONTS.get('small'),
                       padx=8, pady=6, spacing1=1, spacing3=1,
                       cursor='arrow', selectbackground='#CDE4FA',
                       insertwidth=0, state='disabled')
        scroll = ttk.Scrollbar(frame, orient='vertical', command=text.yview)
        text.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        text.pack(side='left', fill='both', expand=True)
        return frame, text

    # -------------------- 白板 --------------------
    def _build_whiteboard(self):
        wv = self.whiteboard_view
        wv.grid_rowconfigure(0, weight=1)
        wv.grid_columnconfigure(0, weight=1)
        wv.grid_columnconfigure(1, minsize=286, weight=0)
        left = tk.Frame(wv, bg='#F5F5F5')
        left.grid(row=0, column=0, sticky='nsew')
        canvas_wrap = tk.Frame(left, bg='#F5F5F5')
        canvas_wrap.pack(fill='both', expand=True, padx=(10, 0), pady=(8, 0))
        self.wb_canvas = tk.Canvas(canvas_wrap, bg='white', highlightthickness=0,
                                   bd=0, cursor='pencil')
        self.wb_canvas.pack(fill='both', expand=True)
        self.wb_canvas.bind('<Configure>', self._wb_on_configure)
        self.wb_canvas.bind('<ButtonPress-1>', self._wb_press)
        self.wb_canvas.bind('<B1-Motion>', self._wb_motion)
        self.wb_canvas.bind('<ButtonRelease-1>', self._wb_release)
        self.wb_back_btn = HoverButton(canvas_wrap, text='返回主界面', icon='chevron',
                                       icon_size=14, bg='white', hover_bg='#EAF4FD',
                                       fg='#7A8A99', font=FONTS.get('small'),
                                       padx=6, pady=2, command=lambda: self.set_mode('main'))
        self.wb_back_btn.place(relx=1.0, x=-10, y=8, anchor='ne')
        # 底部工具栏
        bar = tk.Frame(left, bg='#F1F1F1', height=44)
        bar.pack(fill='x', padx=(10, 0))
        bar.pack_propagate(False)
        self.wb_share_btn = HoverButton(bar, text='共享', icon='whiteboard', icon_size=18,
                                        font=FONTS.get('small'), bg='#DCEBFA',
                                        hover_bg='#CBE3F8', fg='#2B4C6F',
                                        padx=10, pady=4, border_color='#9CC5EC',
                                        command=self.action_whiteboard_share)
        self.wb_share_btn.pack(side='left', padx=(2, 8), pady=6)
        HoverButton(bar, text='新建 ▼', font=FONTS.get('small'), bg='#F1F1F1',
                    hover_bg='#E3EEF8', fg='#333333', padx=8, pady=4,
                    command=self.wb_clear).pack(side='left', padx=2, pady=6)
        HoverButton(bar, text='工具 ▼', icon='gear', icon_size=14, font=FONTS.get('small'),
                    bg='#F1F1F1', hover_bg='#E3EEF8', fg='#333333', padx=6, pady=4,
                    command=lambda: self.wb_open_menu('tools', self.wb_tool_label)
                    ).pack(side='left', padx=2, pady=6)
        self.wb_pen_label = self._wb_menu_button(bar, '笔 ▼', 'whiteboard', self.wb_show_pen_menu)
        self.wb_pen_label.pack(side='left', padx=2, pady=6)
        self.wb_tool_label = self._wb_menu_button(bar, '图形 ▼', 'survey', self.wb_show_shape_menu)
        self.wb_tool_label.pack(side='left', padx=2, pady=6)
        tk.Frame(bar, bg='#D0D0D0', width=1, height=22).pack(side='left', padx=8, pady=10)
        self.wb_swatches = {}
        for color in ('#111111', '#E53935', '#1E88E5', '#43A047'):
            sw = tk.Frame(bar, bg=color, width=18, height=18, cursor='hand2',
                          highlightthickness=2,
                          highlightbackground='#2E8FE6' if color == '#111111' else '#C9CDD2')
            sw.pack(side='left', padx=3, pady=12)
            sw.bind('<Button-1>', lambda e, c=color: self.wb_set_color(c))
            self.wb_swatches[color] = sw
        tk.Frame(bar, bg='#D0D0D0', width=1, height=22).pack(side='left', padx=8, pady=10)
        HoverButton(bar, text='保存', icon='folder', icon_size=16, font=FONTS.get('small'),
                    bg='#F1F1F1', hover_bg='#E3EEF8', fg='#333333', padx=6, pady=3,
                    command=self.wb_save).pack(side='left', padx=2, pady=6)
        HoverButton(bar, text='清空', font=FONTS.get('small'), bg='#F1F1F1',
                    hover_bg='#E3EEF8', fg='#777777', padx=8, pady=4,
                    command=self.wb_clear).pack(side='left', padx=2, pady=6)
        # 右侧学生/历史面板
        right = tk.Frame(wv, bg='#F2F2F2', width=286)
        right.grid(row=0, column=1, sticky='nsew')
        rtab = tk.Frame(right, bg='#E7E7E7', height=36)
        rtab.pack(fill='x')
        rtab.pack_propagate(False)
        self.wb_student_tab = tk.Frame(rtab, bg=C_WHITE, padx=26)
        self.wb_student_tab.pack(side='left', fill='y')
        tk.Label(self.wb_student_tab, text='学生', bg=C_WHITE, fg='#1F5FA8',
                 font=FONTS.get('body_b')).pack(expand=True)
        self.wb_history_tab = tk.Frame(rtab, bg='#E7E7E7', padx=26)
        self.wb_history_tab.pack(side='left', fill='y')
        tk.Label(self.wb_history_tab, text='历史记录', bg='#E7E7E7', fg='#666666',
                 font=FONTS.get('body')).pack(expand=True)
        self.wb_right_body = tk.Frame(right, bg=C_WHITE, highlightbackground='#D5D9DD',
                                      highlightthickness=1)
        self.wb_right_body.pack(fill='both', expand=True, padx=10, pady=(0, 0))
        self.wb_students_box = tk.Frame(self.wb_right_body, bg=C_WHITE)
        self.wb_students_box.pack(fill='both', expand=True)
        rbottom = tk.Frame(right, bg='#F2F2F2', height=38)
        rbottom.pack(fill='x')
        rbottom.pack_propagate(False)
        HoverButton(rbottom, text='协作', icon='people', icon_size=16,
                    font=FONTS.get('small'), bg='#F2F2F2', hover_bg='#E3EEF8',
                    fg='#555555', padx=8, pady=3,
                    command=lambda: self.append_event_now('白板协作：本地演示界面，未下发网络指令')).pack(side='left', padx=4, pady=5)
        HoverButton(rbottom, text='个人绘制', icon='whiteboard', icon_size=16,
                    font=FONTS.get('small'), bg='#F2F2F2', hover_bg='#E3EEF8',
                    fg='#555555', padx=8, pady=3,
                    command=lambda: self.append_event_now('当前为个人绘制模式')).pack(side='left', padx=4, pady=5)
        self._wb_show_hint()

    def _wb_menu_button(self, parent, text, icon, command):
        return HoverButton(parent, text=text, icon=icon, icon_size=16,
                           font=FONTS.get('small'), bg='#F1F1F1',
                           hover_bg='#E3EEF8', fg='#333333', padx=6, pady=4,
                           command=command)

    def _wb_on_configure(self, _event=None):
        if self._wb_hint_id is not None:
            try:
                self.wb_canvas.coords(self._wb_hint_id,
                                      self.wb_canvas.winfo_width() / 2,
                                      self.wb_canvas.winfo_height() / 2)
            except Exception:
                pass

    def _wb_show_hint(self):
        self.wb_canvas.delete('all')
        self._wb_hint_id = self.wb_canvas.create_text(
            self.wb_canvas.winfo_width() / 2, self.wb_canvas.winfo_height() / 2,
            text='请单击“共享”按钮将展示给学生', fill='#7FA8D4',
            font=FONTS.get('heading'))
        self._wb_current = None
        self._wb_preview = None

    def wb_clear(self):
        self._wb_show_hint()

    def wb_set_color(self, color):
        self.wb_color = color
        for c, sw in self.wb_swatches.items():
            sw.configure(highlightbackground='#2E8FE6' if c == color else '#C9CDD2')

    def wb_set_tool(self, tool, width=None):
        self.wb_tool = tool
        if width is not None:
            self.wb_width = width
        cursor = 'pencil' if tool != 'eraser' else 'dotbox'
        try:
            self.wb_canvas.configure(cursor=cursor)
        except Exception:
            pass

    def wb_show_pen_menu(self):
        items = [
            dict(title='细笔', desc='线宽 1', icon='whiteboard',
                 command=lambda: self.wb_set_tool('pen', 1)),
            dict(title='中笔', desc='线宽 2', icon='whiteboard',
                 command=lambda: self.wb_set_tool('pen', 2)),
            dict(title='粗笔', desc='线宽 4', icon='whiteboard',
                 command=lambda: self.wb_set_tool('pen', 4)),
        ]
        self._show_wb_dropdown(self.wb_pen_label, items)

    def wb_show_shape_menu(self):
        items = [
            dict(title='直线', desc='拖动绘制直线', icon='survey',
                 command=lambda: self.wb_set_tool('line')),
            dict(title='矩形', desc='拖动绘制矩形', icon='window',
                 command=lambda: self.wb_set_tool('rect')),
            dict(title='椭圆', desc='拖动绘制椭圆', icon='clock',
                 command=lambda: self.wb_set_tool('ellipse')),
            dict(title='自由笔', desc='最常用的书写工具', icon='whiteboard',
                 command=lambda: self.wb_set_tool('pen')),
        ]
        self._show_wb_dropdown(self.wb_tool_label, items)

    def wb_open_menu(self, which, anchor):
        items = [
            dict(title='橡皮擦', desc='擦除笔迹', icon='folder',
                 command=lambda: self.wb_set_tool('eraser'),
                 ),
            dict(title='自由笔', desc='恢复正常书写', icon='whiteboard',
                 command=lambda: self.wb_set_tool('pen')),
            dict(title='清空画板', desc='清除全部内容', icon='stop',
                 command=self.wb_clear),
        ]
        self._show_wb_dropdown(anchor, items)

    def _show_wb_dropdown(self, anchor, items):
        self.show_dropdown(anchor.winfo_rootx(), anchor.winfo_rooty() + anchor.winfo_height() + 2,
                           items, width=220)
        # 下拉项回调后需把焦点还给画布，这里不强制抢占

    def _wb_coords(self, event):
        return (event.x, event.y)

    def _wb_press(self, event):
        if self._wb_hint_id is not None:
            try:
                self.wb_canvas.delete(self._wb_hint_id)
            except Exception:
                pass
            self._wb_hint_id = None
        x, y = self._wb_coords(event)
        self._wb_start = (x, y)
        self._wb_drag = True
        if self.wb_tool in ('pen', 'eraser'):
            color = 'white' if self.wb_tool == 'eraser' else self.wb_color
            width = 16 if self.wb_tool == 'eraser' else self.wb_width
            self._wb_current = self.wb_canvas.create_line(
                x, y, x + 1, y + 1, fill=color, width=width,
                capstyle='round', smooth=True, tags=('stroke',))
        else:
            self._wb_preview = None

    def _wb_motion(self, event):
        if not self._wb_drag:
            return
        x, y = self._wb_coords(event)
        if self.wb_tool in ('pen', 'eraser'):
            if self._wb_current is not None:
                self.wb_canvas.coords(self._wb_current,
                                      *self.wb_canvas.coords(self._wb_current), x, y)
        else:
            x0, y0 = self._wb_start
            if self._wb_preview is not None:
                self.wb_canvas.delete(self._wb_preview)
            outline = self.wb_color
            if self.wb_tool == 'line':
                self._wb_preview = self.wb_canvas.create_line(
                    x0, y0, x, y, fill=outline, width=self.wb_width + 1,
                    capstyle='round', tags=('stroke',))
            elif self.wb_tool == 'rect':
                self._wb_preview = self.wb_canvas.create_rectangle(
                    x0, y0, x, y, outline=outline, width=self.wb_width + 1,
                    tags=('stroke',))
            elif self.wb_tool == 'ellipse':
                self._wb_preview = self.wb_canvas.create_oval(
                    x0, y0, x, y, outline=outline, width=self.wb_width + 1,
                    tags=('stroke',))

    def _wb_release(self, _event):
        self._wb_drag = False
        self._wb_current = None
        self._wb_preview = None

    def wb_save(self):
        try:
            path = filedialog.asksaveasfilename(
                parent=self.root, title='保存白板',
                defaultextension='.ps',
                filetypes=[('PostScript 文件', '*.ps'), ('所有文件', '*.*')])
            if not path:
                return
            self.wb_canvas.postscript(file=path, colormode='color')
            self.append_event_now(f'白板已保存：{path}')
        except Exception as e:
            OfficialDialog.alert(self.root, f'保存白板失败：{e}', kind='error')

    def _rebuild_wb_students(self):
        box = self.wb_students_box
        for w in box.winfo_children():
            w.destroy()
        if not self.students_snapshot:
            tk.Label(box, text='暂无学生连接', bg=C_WHITE, fg='#999999',
                     font=FONTS.get('text')).pack(pady=20)
            return
        for sip, st, info in self.students_snapshot:
            selected = sip in self.selected
            row = tk.Frame(box, bg=C_WHITE, cursor='hand2')
            row.pack(fill='x', padx=8, pady=3)
            mark = tk.Canvas(row, width=16, height=16, bg=C_WHITE,
                             highlightthickness=0, bd=0, cursor='hand2')
            mark.pack(side='left', padx=(0, 6))
            mark.create_rectangle(2, 2, 14, 14, outline='#8FA0B2', fill='white')
            if selected:
                mark.create_line(4, 8, 7, 11, fill=C_BLUE_DARK, width=2)
                mark.create_line(7, 11, 12, 5, fill=C_BLUE_DARK, width=2)
            name = info.get('name') or sip
            if len(name) > 16:
                name = name[:15] + '…'
            label = tk.Label(row, text=name, bg=C_WHITE,
                             fg='#333333' if selected else '#666666',
                             font=FONTS.get('text'), anchor='w')
            label.pack(side='left', fill='x', expand=True)
            def toggle(_e, s=sip):
                cur = set(self.selected)
                if s in cur:
                    cur.discard(s)
                else:
                    cur.add(s)
                self.set_selection(cur)
            for w in (row, mark, label):
                w.bind('<Button-1>', toggle)

    # -------------------- 日志与轮询 --------------------
    def _setup_logging_bridge(self):
        self.log_queue = queue.Queue()
        self.gui_handler = GuiLogHandler(self.log_queue)
        logging.getLogger().addHandler(self.gui_handler)
        self._orig_stdout, self._orig_stderr = sys.stdout, sys.stderr
        sys.stdout = QueueStream(self.log_queue, 'out')
        sys.stderr = QueueStream(self.log_queue, 'err')

    def _start_engine(self):
        if globals().get('_gui_engine_started'):
            return
        globals()['_gui_engine_started'] = True
        logger.info('启动 4 个后台线程')
        for target, name in ((broadcast, 'broadcast'), (session_anno, 'session_anno'),
                             (session_recv, 'session_recv'), (main_recv, 'main_recv')):
            threading.Thread(target=target, name=name, daemon=True).start()
        if self.demo:
            self._inject_demo_students()

    def _inject_demo_students(self):
        demo_people = [
            ('192.0.2.11', 'D', 'Administrator', 'Windows 10 专业版',
             'DESKTOP-8H2K1', 'AA:BB:CC:00:11:01'),
            ('192.0.2.12', 'STUDENT-02', 'student', 'Windows 11 家庭版',
             'DESKTOP-8H2K2', 'AA:BB:CC:00:11:02'),
            ('192.0.2.13', '机房-03', 'user03', 'Windows 10 教育版',
             'DESKTOP-8H2K3', 'AA:BB:CC:00:11:03'),
            ('192.0.2.14', 'STUDENT-04', 'user04', 'Windows 10 专业版',
             'DESKTOP-8H2K4', 'AA:BB:CC:00:11:04'),
        ]
        for sip, name, user, osname, host, mac in demo_people:
            students[sip] = {
                'logged_in': True,
                'info': {'name': name, 'user': user, 'os': osname,
                         'osver': '22H2', 'mac': mac, 'mem': '8192 MB',
                         'cpu_vendor': 'GenuineIntel',
                         'cpu_model': 'Intel(R) Core(TM) i5-10400 CPU @ 2.90GHz'},
            }
        logger.info('[演示] 已注入 %d 个示例学生（仅界面预览，不参与真实网络交互）', len(demo_people))

    def _show_initial_state(self):
        self.current_tab = 'event'
        self._style_tabs()
        self._switch_tab_visuals()
        self.left_status.configure(text=f'本机 {ip} · 频道 {CHANNEL_ID}')
        self.append_event_now(f'教师端已就绪：本机 {ip}，频道 {CHANNEL_ID}')
        self.append_event_now(f'主发现：{MCAST}:{PORT}')
        self.append_event_now(f'会话：{SMCAST}:{SPORT}')
        self.append_event_now('等待学生端登录，学生上线后会自动出现在左侧列表')
        self.append_event_now('提示：双击学生卡片打开屏幕监视，右键卡片可查看更多操作')
        self._refresh_time()
        self._refresh_students(force=True)
        # 激活校验通过后才显示主窗口（_activation_success -> _reveal_main_window）。

    def _poll_loop(self):
        if self.closing:
            return
        try:
            self._drain_queue()
            self._refresh_students()
            self._refresh_time()
        except Exception:
            logger.error('[界面] 轮询异常：%s', _traceback.format_exc())
        if not self.closing:
            self.root.after(160, self._poll_loop)

    def _refresh_time(self):
        try:
            self.clock_label.configure(text=datetime.datetime.now().strftime('%H:%M'))
        except Exception:
            pass

    def _drain_queue(self):
        for _ in range(600):
            try:
                item = self.log_queue.get_nowait()
            except queue.Empty:
                break
            if item[0] == 'log':
                _kind, levelno, msg = item
                if levelno < logging.INFO:
                    continue
                if msg.startswith('图形界面已启动'):
                    continue
                self.append_event(msg, levelno=levelno)
                m = re.match(r'^\[MESS\] 来自 ([\d.]+):\d+ 的聊天消息：(.*)$', msg)
                if m:
                    self.append_message(f'收到 {m.group(1)}：{m.group(2)}', 'recv')
            else:
                self.append_event(item[1], tag='out')

    def append_event_now(self, text):
        self.append_event(text, tag='info', add_time=True)

    def append_event(self, text, levelno=logging.INFO, tag=None, add_time=True):
        if self.closing:
            return
        try:
            if tag is None:
                if levelno >= logging.ERROR:
                    tag = 'err'
                elif levelno >= logging.WARNING:
                    tag = 'warn'
                else:
                    tag = 'info'
            lines = str(text).splitlines() or ['']
            ts = datetime.datetime.now().strftime('%H:%M:%S') if add_time else ''
            widget = self.event_text
            widget.configure(state='normal')
            for i, line in enumerate(lines):
                if i == 0:
                    if ts:
                        widget.insert('end', ts + '  ', ('time',))
                    widget.insert('end', line + '\n', (tag,))
                else:
                    widget.insert('end', '         ' + line + '\n', (tag,))
            # 限制历史长度
            line_count = int(widget.index('end-1c').split('.')[0])
            if line_count > 700:
                widget.delete('1.0', '120.0')
            widget.configure(state='disabled')
            widget.see('end')
            if self.current_tab != 'event':
                # 事件页未显示时不抢焦点，仅保持内容
                pass
        except Exception:
            pass

    def append_message(self, text, tag='info'):
        try:
            ts = datetime.datetime.now().strftime('%H:%M:%S')
            self.message_log.append(f'[{ts}] {text}')
            widget = self.msg_text
            widget.configure(state='normal')
            widget.insert('end', ts + '  ', ('time',))
            widget.insert('end', str(text) + '\n', (tag,))
            widget.configure(state='disabled')
            widget.see('end')
            if getattr(self, 'current_tab', 'event') != 'msg':
                self.unread_messages += 1
                self._style_tabs()
        except Exception:
            pass

    # -------------------- 学生列表刷新与选择 --------------------
    def _collect_snapshot(self):
        result = []
        try:
            items = list(students.items())
        except Exception:
            return result
        for sip, st in items:
            if not isinstance(st, dict):
                continue
            info = st.get('info') or {}
            try:
                info = dict(info)
            except Exception:
                info = {}
            meta = (info.get('name'), info.get('user'), info.get('os'),
                    len(st.get('processes') or []), len(st.get('windows') or []))
            result.append((sip, meta, info))
        result.sort(key=lambda t: t[0])
        return result

    def _refresh_students(self, force=False):
        raw = self._collect_snapshot()
        sig = tuple((sip, meta) for sip, meta, _info in raw)
        if not force and sig == self.snapshot_sig:
            return
        old_sips = {sip for sip, _, _ in self.students_snapshot}
        self.students_snapshot = [(sip, {}, info) for sip, _meta, info in raw]
        sips = [sip for sip, _, _ in self.students_snapshot]
        if old_sips or sips:
            new_sips = [s for s in sips if s not in old_sips]
            gone = old_sips - set(sips)
            if new_sips and self.snapshot_sig is not None:
                for s in new_sips:
                    info = next((i for x, _, i in self.students_snapshot if x == s), {})
                    logger.info('[界面] 学生上线：%s %s', s, info.get('name', ''))
            if gone:
                self.selected.intersection_update(sips)
                logger.info('[界面] 学生离线：%s', ', '.join(sorted(gone)))
        self.selected.intersection_update(sips)
        self.snapshot_sig = sig
        self.student_canvas.set_data(self.students_snapshot, self.selected)
        self._update_count()
        if self.mode == 'whiteboard':
            self._rebuild_wb_students()

    def _update_count(self):
        try:
            self.count_label.configure(
                text=f'{len(self.selected):02d}/{len(self.students_snapshot):02d}')
        except Exception:
            pass

    def set_selection(self, new_selection):
        new_selection = set(new_selection)
        if new_selection == self.selected:
            return
        self.selected = new_selection
        self.student_canvas.set_data(self.students_snapshot, self.selected)
        self._update_count()
        if self.mode == 'whiteboard':
            self._rebuild_wb_students()
        if self.monitor_window is not None:
            self.monitor_window.on_selection_changed()

    def target_sips(self):
        all_sips = [sip for sip, _, _ in self.students_snapshot]
        sel = [s for s in all_sips if s in self.selected]
        return sel if sel else all_sips

    def require_students(self, feature):
        if self.students_snapshot:
            return True
        OfficialDialog.alert(
            self.root, f'在开始 {feature} 之前，必须先至少连接一个学生', kind='error')
        return False

    def set_view_mode(self, mode):
        self.view_mode = mode
        self.student_canvas.set_mode(mode)
        if mode == 'icon':
            self.view_icon_btn.set_bg(C_BLUE_LIGHT, '#CFE7FA')
            self.view_icon_btn.configure(fg='#1F5FA8')
            self.view_list_btn.set_bg('#F7F7F7', '#E3F0FB')
            self.view_list_btn.configure(fg='#555555')
        else:
            self.view_list_btn.set_bg(C_BLUE_LIGHT, '#CFE7FA')
            self.view_list_btn.configure(fg='#1F5FA8')
            self.view_icon_btn.set_bg('#F7F7F7', '#E3F0FB')
            self.view_icon_btn.configure(fg='#555555')

    def switch_tab(self, key):
        self.current_tab = key
        if key == 'msg':
            self.unread_messages = 0
        self._style_tabs()
        self._switch_tab_visuals()
        if key == 'event':
            self.event_text.see('end')
        else:
            self.msg_text.see('end')

    def _switch_tab_visuals(self):
        if self.current_tab == 'event':
            self.event_frame.tkraise()
        else:
            self.msg_frame.tkraise()

    def _run_async(self, fn, *args, label='任务'):
        def worker():
            try:
                fn(*args)
            except Exception as e:
                logger.error('[界面] %s失败：%s', label, e, exc_info=True)
        threading.Thread(target=worker, name='gui-task', daemon=True).start()

    # -------------------- 顶部工具栏 --------------------
    def on_tool_click(self, spec, arrow):
        key = spec['key']
        if key == 'whiteboard':
            if arrow and spec.get('menu'):
                self.show_tool_menu(spec)
            else:
                self.action_whiteboard()
            return
        if spec.get('action') == 'menu' or arrow:
            self.show_tool_menu(spec)
            return
        dispatch = {
            'broadcast': self.action_broadcast,
            'voice': lambda: self.action_unsupported('语音广播'),
            'cinema': lambda: self.action_unsupported('网络影院'),
            'video_live': lambda: self.action_unsupported('视频直播'),
            'student_demo': self.action_student_demo,
            'monitor': self.action_monitor,
            'remote': lambda: self.open_remote('run'),
            'discuss': lambda: self.open_chat(),
            'groups': self.open_groups,
        }
        fn = dispatch.get(key)
        if fn:
            if self.mode == 'whiteboard':
                self.set_mode('main')
            fn()

    def show_tool_menu(self, spec):
        key = spec['key']
        items = self._tool_menu_items(key)
        if not items:
            return
        btn = self.tool_buttons[key]
        x, y = btn.anchor_bottom_left()
        width = 300 if key in ('exam', 'monitor', 'remote', 'student_demo') else 270
        self.show_dropdown(x, y, items, width=width)

    def show_dropdown(self, x, y, items, width=270):
        if self.dropdown is not None:
            try:
                self.dropdown.close()
            except Exception:
                pass
        self.dropdown = DropdownMenu(self, x, y, items, width=width)

    def _mi(self, title, desc, icon, command):
        return dict(title=title, desc=desc, icon=icon, command=command)

    def _unsupported_cb(self, title, feature):
        def cb():
            if not self.require_students(title):
                return
            self.show_unsupported(title, feature)
        return cb

    def _tool_menu_items(self, key):
        S = self
        if key == 'student_demo':
            return [
                S._mi('连续观看选中学生', '打开学生屏幕实时观看窗口', 'student_demo', S.action_student_demo),
                S._mi('屏幕监视', '以多画面方式查看学生屏幕预览', 'monitor', S.action_monitor),
                S._mi('停止连续观看', '停止所有正在观看的学生屏幕', 'stop', S.action_stop_views),
            ]
        if key == 'monitor':
            return [
                S._mi('屏幕监视', '打开监视窗口查看学生屏幕预览', 'monitor', S.action_monitor),
                S._mi('连续观看选中学生', '启动 TCP/UMSP 实时屏幕观看', 'student_demo', S.action_student_demo),
                S._mi('请求预览画面', '向选中学生重新请求屏幕缩略图', 'window', S.action_request_preview),
                S._mi('停止全部观看/远控', '结束所有连续观看与远程控制会话', 'stop', S.action_stop_all),
            ]
        if key == 'remote':
            return [
                S._mi('远程命令...', '远程运行程序、打开网页或文件', 'remote', lambda: S.open_remote('run')),
                S._mi('进程与窗口...', '结束学生机进程或应用程序', 'window', lambda: S.open_remote('proc')),
                S._mi('远程关机/重启...', '立即或倒计时关机、重启', 'clock', lambda: S.open_remote('power')),
                S._mi('学生信息...', '查看学生机计算机名、系统、CPU、内存', 'info', lambda: S.open_remote('info')),
            ]
        if key == 'discuss':
            return [
                S._mi('发送消息...', '向选中学生发送聊天消息', 'chat', lambda: S.open_chat()),
                S._mi('查看消息记录...', '打开消息窗口查看收发记录', 'discuss', lambda: S.open_chat()),
            ]
        if key == 'groups':
            return [
                S._mi('分组教学...', '将选中学生分组并批量操作', 'groups', S.open_groups),
                S._mi('群发消息...', '向选中学生群发聊天消息', 'chat', lambda: S.open_chat()),
            ]
        if key == 'exam':
            return [
                S._mi('新建试卷...', '创建本地试卷；学生在浏览器答题', 'exam', lambda: S.open_exam_editor()),
                S._mi('开始考试...', '选择试卷并启动本地网页考试', 'exam', S.open_exam_window),
                S._mi('评分与导出...', '给答卷评分并导出 CSV 成绩', 'exam', S.open_exam_window),
            ]
        if key == 'survey':
            return [
                S._mi('创建调查', '创建问卷或调查题目', 'survey', S._unsupported_cb('创建调查', '调查')),
                S._mi('开始调查', '向学生发布调查', 'survey', S._unsupported_cb('开始调查', '调查')),
                S._mi('查看统计', '查看调查结果统计', 'survey', S._unsupported_cb('查看统计', '调查')),
            ]
        if key == 'quiz':
            return [
                S._mi('发起抢答', '先抢先得，学生按抢答键参与', 'quiz', lambda: S.open_response_window(0)),
                S._mi('开始问答', '学生输入答案，自动判分', 'exam', lambda: S.open_response_window(1)),
                S._mi('抢答/问答控制面板', '查看状态、公布结果、下一题', 'window', lambda: S.open_response_window(-1)),
            ]
        if key == 'distribute':
            return [
                S._mi('添加文件', '选择要分发的文件', 'distribute', S._unsupported_cb('添加文件', '文件分发')),
                S._mi('分发文件', '将文件分发到学生机', 'distribute', S._unsupported_cb('分发文件', '文件分发')),
                S._mi('分发记录', '查看历史分发记录', 'distribute', S._unsupported_cb('分发记录', '文件分发')),
            ]
        if key == 'collect':
            return [
                S._mi('添加文件', '设置要收集的文件', 'collect', S._unsupported_cb('添加文件', '文件收集')),
                S._mi('开始收集', '从学生机收集文件', 'collect', S._unsupported_cb('开始收集', '文件收集')),
                S._mi('收集记录', '查看历史收集记录', 'collect', S._unsupported_cb('收集记录', '文件收集')),
            ]
        return []

    def show_add_menu(self):
        items = [
            self._mi('刷新学生列表', '重新读取已登录学生', 'people', lambda: self._refresh_students(force=True)),
            self._mi('全选学生', '选中所有已登录学生', 'people', lambda: self.select_all_students()),
            self._mi('取消选择', '清空当前选择', 'stop', lambda: self.set_selection(set())),
            '-',
            self._mi('创建分组', '对选中学生进行分组', 'groups', self.open_groups),
            self._mi('打开日志目录', '查看运行日志与屏幕预览图', 'folder', self.open_logs_dir),
        ]
        b = self.plus_btn
        self.show_dropdown(b.winfo_rootx(), b.winfo_rooty() + b.winfo_height() + 2,
                           items, width=240)

    def select_all_students(self):
        self.set_selection({s for s, _, _ in self.students_snapshot})

    def show_student_menu(self, sip, x, y):
        S = self
        info = next((i for s, _, i in self.students_snapshot if s == sip), {})
        name = info.get('name') or sip
        items = [
            S._mi(f'查看屏幕监视  ({name})', '打开该学生的屏幕预览', 'monitor',
                  lambda: S.open_monitor_for([sip])),
            S._mi('连续观看屏幕', '启动 TCP/UMSP 实时画面', 'student_demo',
                  lambda: S.start_view_for(sip)),
            S._mi('远程控制', '进入带键鼠输入的交互式远控', 'remote',
                  lambda: S.start_control_for(sip)),
            S._mi('发送消息...', '向该学生发送聊天消息', 'chat',
                  lambda: S.open_chat([sip])),
            S._mi('学生信息', '请求并查看学生机系统信息', 'info',
                  lambda: S.open_student_info(sip)),
            '-',
            S._mi('黑屏安静', (f'黑屏 {"永久" if not S.blackscreen_timeout else str(S.blackscreen_timeout) + " 秒"}并锁定键鼠' if S.lock_input else '仅黑屏不锁键鼠'),
                  'blackscreen', lambda: S.action_blackscreen([sip])),
            S._mi('解除黑屏', '取消黑屏并解锁键鼠', 'unblackscreen',
                  lambda: S.action_unlock([sip])),
            S._mi('远程关机/重启...', '打开电源管理', 'clock',
                  lambda: S.open_remote('power', [sip])),
        ]
        self.show_dropdown(x, y, items, width=280)

    def open_student_info(self, sip):
        self._run_async(request_info, sip, 0, label='请求学生信息')
        self.open_remote('info', [sip])

    # -------------------- 菜单/动作实现 --------------------
    def action_unsupported(self, feature):
        if not self.require_students(feature):
            return
        self.show_unsupported(feature)

    def show_unsupported(self, title, feature=None):
        if feature and feature != title:
            head = f'“{title}”属于原版教师端的“{feature}”功能，'
        else:
            head = f'“{title}”是原版教师端的界面功能，'
        msg = (head + '当前第三方教师端模拟器未实现对应的网络协议。\n\n'
               '本模拟器已实现：屏幕监视 / 连续观看 / 远程控制 / 黑屏与解锁 / 聊天 / '
               '学生信息 / 进程与窗口管理 / 远程运行 / 打开网页 / 关机与重启。')
        OfficialDialog.alert(self.root, msg, kind='info')

    def action_whiteboard(self):
        self.set_mode('whiteboard' if self.mode != 'whiteboard' else 'main')

    def set_mode(self, mode):
        if mode == self.mode:
            return
        self.mode = mode
        self.close_dropdown()
        if mode == 'whiteboard':
            self.main_view.pack_forget()
            self.whiteboard_view.pack(fill='both', expand=True)
            self.tool_buttons['whiteboard'].set_active(True)
            self._rebuild_wb_students()
            self.wb_canvas.after(30, self._wb_sync_hint)
        else:
            self.whiteboard_view.pack_forget()
            self.main_view.pack(fill='both', expand=True)
            self.tool_buttons['whiteboard'].set_active(False)
            self.student_canvas._draw()

    def _wb_sync_hint(self):
        if self._wb_hint_id is not None:
            try:
                self.wb_canvas.coords(self._wb_hint_id,
                                      self.wb_canvas.winfo_width() / 2,
                                      self.wb_canvas.winfo_height() / 2)
            except Exception:
                pass

    def close_dropdown(self):
        if self.dropdown is not None:
            try:
                self.dropdown.close()
            except Exception:
                pass
            self.dropdown = None

    def action_whiteboard_share(self):
        if not self.require_students('共享白板'):
            return
        sips = self.target_sips()
        self.wb_sharing = not self.wb_sharing
        if self.wb_sharing:
            self.wb_share_btn.configure(text='停止共享')
            self.append_event_now(f'白板演示：已进入共享状态（{len(sips)} 位学生，本地界面演示）')
        else:
            self.wb_share_btn.configure(text='共享')
            self.append_event_now('白板演示：已停止共享')

    def action_student_demo(self):
        if not self.require_students('学生演示'):
            return
        sips = self.target_sips()
        logger.info('[界面] 开始连续观看：%s', ', '.join(sips))
        def job():
            for sip in sips:
                if start_remote_view(sip):
                    logger.info('[界面] 已启动连续观看：%s', sip)
                else:
                    logger.warning('[界面] 连续观看启动失败：%s', sip)
                time.sleep(0.08)
        self._run_async(job, label='连续观看')

    def start_view_for(self, sip):
        def job():
            if start_remote_view(sip):
                logger.info('[界面] 已启动连续观看：%s', sip)
            else:
                logger.warning('[界面] 连续观看启动失败：%s', sip)
        self._run_async(job, label='连续观看')

    def start_control_for(self, sip):
        def job():
            with remote_state_lock:
                session = remote_views.get(sip)
            if session is None:
                if not start_remote_view(sip):
                    logger.warning('[界面] 无法进入远程控制：观看通道未建立（%s）', sip)
                    return
                with remote_state_lock:
                    session = remote_views.get(sip)
            if session is not None:
                session.enable_interactive_player()
            if session is None or not session.connected_event.wait(6.0):
                logger.warning('[界面] 远程控制未启动：等待屏幕通道超时（%s）', sip)
                return
            port = start_remote_control(sip)
            if port:
                logger.info('[界面] 远程控制已启动：%s:%s', sip, port)
            else:
                logger.warning('[界面] 远程控制启动失败：%s', sip)
        self._run_async(job, label='远程控制')

    def action_monitor(self):
        if not self.require_students('监控'):
            return
        self.open_monitor_for(self.target_sips())

    def open_monitor_for(self, sips):
        sips = [s for s in sips if any(s == x for x, _, _ in self.students_snapshot)]
        if not sips:
            return
        if self.monitor_window is not None:
            try:
                self.monitor_window.close()
            except Exception:
                pass
            self.monitor_window = None
        self.monitor_window = MonitorWindow(self, sips)

    def action_request_preview(self):
        if not self.require_students('请求预览'):
            return
        sips = self.target_sips()
        def job():
            for sip in sips:
                request_preview(sip)
                time.sleep(0.05)
        self._run_async(job, label='请求预览')

    def action_blackscreen(self, sips=None):
        if sips is None:
            if not self.require_students('黑屏安静'):
                return
            sips = self.target_sips()
        if not sips:
            return
        timeout = self.blackscreen_timeout
        lock = self.lock_input
        text = self.blackscreen_text.strip() or None
        logger.info('[界面] 黑屏安静 -> %s（锁键鼠=%s，超时=%s 秒）',
                    ', '.join(sips), lock, timeout)
        def job():
            for sip in sips:
                send_blackscreen(sip, lock_input=lock, timeout=timeout, text=text)
                time.sleep(0.05)
        self._run_async(job, label='黑屏安静')

    def action_unlock(self, sips=None):
        if sips is None:
            if not self.require_students('取消黑屏安静'):
                return
            sips = self.target_sips()
        if not sips:
            return
        logger.info('[界面] 解除黑屏/锁定 -> %s', ', '.join(sips))
        def job():
            for sip in sips:
                send_unlock(sip)
                time.sleep(0.05)
        self._run_async(job, label='解除黑屏')

    def action_stop_views(self):
        logger.info('[界面] 停止所有连续观看会话')
        def job():
            with remote_state_lock:
                sips = list(remote_views.keys())
            for sip in sips:
                try:
                    stop_remote_view(sip)
                except Exception as e:
                    logger.warning('[界面] 停止观看 %s 失败：%s', sip, e)
        self._run_async(job, label='停止连续观看')

    def action_stop_all(self):
        logger.info('[界面] 阻止：停止全部预览/连续观看/远程控制会话')
        def job():
            with remote_state_lock:
                view_sips = list(remote_views.keys())
                ctrl_sips = list(remote_controls.keys())
            for sip in ctrl_sips:
                try:
                    stop_remote_control(sip)
                except Exception as e:
                    logger.warning('[界面] 停止远控 %s 失败：%s', sip, e)
            for sip in view_sips:
                try:
                    stop_remote_view(sip, notify=False)
                except Exception as e:
                    logger.warning('[界面] 停止观看 %s 失败：%s', sip, e)
            logger.info('[界面] 已停止 %d 个远控会话、%d 个连续观看会话',
                        len(ctrl_sips), len(view_sips))
        self._run_async(job, label='阻止')

    def on_auto_connect_switch(self, on):
        self.auto_connect = bool(on)
        state = '开启' if on else '关闭'
        self.append_event_now(f'自动连接：{state}（模拟器仍持续发送 NANC/CANC 宣告以保证学生发现）')

    def show_manage_menu(self):
        items = [
            self._mi('全选学生', '选中所有已登录学生', 'people', self.select_all_students),
            self._mi('取消选择', '清空选中状态', 'stop', lambda: self.set_selection(set())),
            self._mi('自动连接：' + ('关闭' if self.auto_connect else '开启'),
                     '切换自动连接开关', 'autoconnect',
                     lambda: self._toggle_auto_connect()),
            '-',
            self._mi('刷新列表', '重新读取学生列表', 'people', lambda: self._refresh_students(force=True)),
            self._mi('设置...', '黑屏参数、日志级别等', 'gear', self.open_settings),
            self._mi('帮助', '查看功能说明与快捷操作', 'help', self.open_help),
        ]
        b = self.manage_cell
        self.show_dropdown(b.winfo_rootx(), b.winfo_rooty() + b.winfo_height() + 2,
                           items, width=250)

    def _toggle_auto_connect(self):
        self.auto_connect = not self.auto_connect
        try:
            self.quick_cells['auto'].switch.set(self.auto_connect)
        except Exception:
            pass
        self.on_auto_connect_switch(self.auto_connect)

    def open_remote(self, tab='run', sips=None):
        if not self.require_students('远程命令'):
            return
        if self.remote_window is not None:
            try:
                self.remote_window.close()
            except Exception:
                pass
            self.remote_window = None
        self.remote_window = RemoteCommandWindow(self, tab=tab, initial_sips=sips)

    def open_chat(self, sips=None):
        if not self.require_students('讨论'):
            return
        if self.chat_window is not None:
            try:
                self.chat_window.close()
            except Exception:
                pass
            self.chat_window = None
        self.chat_window = ChatWindow(self, initial_sips=sips)

    def open_groups(self):
        if not self.require_students('分组教学'):
            return
        if self.group_window is not None:
            try:
                self.group_window.close()
            except Exception:
                pass
            self.group_window = None
        self.group_window = GroupWindow(self)

    def open_settings(self):
        if self.settings_window is not None:
            try:
                self.settings_window.lift()
                self.settings_window.focus_set()
                return
            except Exception:
                self.settings_window = None
        self.settings_window = SettingsWindow(self)

    def open_help(self):
        if self.help_window is not None:
            try:
                self.help_window.lift()
                self.help_window.focus_set()
                return
            except Exception:
                self.help_window = None
        self.help_window = HelpWindow(self)

    def open_logs_dir(self):
        try:
            os.makedirs(LOG_DIR, exist_ok=True)
            if IS_WIN:
                os.startfile(LOG_DIR)
            elif IS_MAC:
                subprocess.Popen(['open', LOG_DIR])
            else:
                subprocess.Popen(['xdg-open', LOG_DIR])
        except Exception as e:
            logger.warning('[界面] 打开日志目录失败：%s', e)

    # -------------------- 侧栏折叠 / 窗口控制 --------------------
    def toggle_sidebar(self):
        self.sidebar_visible = not self.sidebar_visible
        if self.sidebar_visible:
            self.sidebar.grid()
        else:
            self.sidebar.grid_remove()
        if self.mode == 'main':
            self.student_canvas._draw()

    def minimize(self):
        try:
            self._pending_borderless = True
            self.root.overrideredirect(False)
            self.root.update_idletasks()
            self.root.iconify()
        except Exception:
            self._pending_borderless = False
            try:
                self.root.overrideredirect(True)
            except Exception:
                pass

    def _on_root_map(self, _event=None):
        if not self._pending_borderless or self.closing:
            return
        self._pending_borderless = False
        self.root.after(20, self._restore_borderless)

    def _restore_borderless(self):
        try:
            if not self.closing:
                self.root.overrideredirect(True)
                self.root.lift()
        except Exception:
            pass

    def toggle_maximize(self):
        root = self.root
        try:
            if self.maximized:
                self.maximized = False
                root.geometry(getattr(self, '_pre_max_geometry', None) or self.normal_geometry)
                self.max_btn.set_icon('win_max')
            else:
                self.maximized = True
                self._pre_max_geometry = root.geometry()
                sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
                root.geometry(f'{sw}x{sh}+0+0')
                self.max_btn.set_icon('win_restore')
        except Exception:
            pass

    def close(self):
        if self.closing:
            return
        self.closing = True
        try:
            self.close_dropdown()
        except Exception:
            pass
        for attr in ('monitor_window', 'remote_window', 'chat_window',
                     'group_window', 'settings_window', 'help_window',
                     'response_window', 'activation_window',
                     'exam_window', 'exam_editor_window'):
            w = getattr(self, attr, None)
            if w is not None:
                try:
                    w.close()
                except Exception:
                    try:
                        w.destroy()
                    except Exception:
                        pass
                setattr(self, attr, None)
        try:
            self._shutdown_response()
        except Exception:
            pass
        try:
            globals()['running'] = False
        except Exception:
            pass
        for sip in list(remote_views.keys()):
            try:
                stop_remote_view(sip, notify=False)
            except Exception:
                pass
        for sip in list(remote_controls.keys()):
            try:
                stop_remote_control(sip, notify=False)
            except Exception:
                pass
        try:
            logging.getLogger().removeHandler(self.gui_handler)
        except Exception:
            pass
        try:
            sys.stdout = self._orig_stdout
            sys.stderr = self._orig_stderr
        except Exception:
            pass
        try:
            self.root.quit()
            self.root.destroy()
        except Exception:
            pass


def _center_window(win, parent, width, height, y_offset=0):
    """把子窗口居中到主窗口。"""
    try:
        win.update_idletasks()
        px, py = parent.winfo_rootx(), parent.winfo_rooty()
        pw, ph = parent.winfo_width(), parent.winfo_height()
        sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
        if pw <= 1 or ph <= 1:
            pw, ph = sw, sh
        x = px + (pw - width) // 2
        y = py + (ph - height) // 2 + y_offset
        x = max(10, min(x, sw - width - 10))
        y = max(10, min(y, sh - height - 40))
        win.geometry(f'{width}x{height}+{x}+{y}')
    except Exception:
        win.geometry(f'{width}x{height}')


def _style_entry(entry):
    try:
        entry.configure(relief='flat', bg='#F7F9FB', highlightthickness=1,
                        highlightbackground='#C9D3DD', highlightcolor=C_BLUE,
                        insertbackground='#333333')
    except Exception:
        pass


class MonitorWindow(tk.Toplevel):
    """屏幕监视窗口：多画面显示学生屏幕预览（来自 LANT/TNAL 缩略图）。"""

    def __init__(self, app, sips):
        super().__init__(app.root)
        self.app = app
        self.sips = list(sips)
        self.closed = False
        self.tiles = {}
        self._poll_id = None
        self.configure(bg='#5C5C5C')
        self.title('屏幕监视 - ' + APP_TITLE)
        self.protocol('WM_DELETE_WINDOW', self.close)
        try:
            self.transient(app.root)
        except Exception:
            pass
        top = tk.Frame(self, bg='#4B4B4B', height=46)
        top.pack(fill='x')
        top.pack_propagate(False)
        tk.Label(top, text='屏幕监视', bg='#4B4B4B', fg='white',
                 font=FONTS.get('heading')).pack(side='left', padx=(14, 10))
        self.summary = tk.Label(top, text=f'{len(self.sips)} 位学生 · 双击画面可连续观看',
                                bg='#4B4B4B', fg='#C9CED3', font=FONTS.get('text'))
        self.summary.pack(side='left')
        HoverButton(top, text='关闭', icon='stop', icon_size=16, bg='#4B4B4B',
                    hover_bg='#3B3B3B', fg='white', font=FONTS.get('text'),
                    padx=8, pady=4, command=self.close).pack(side='right', padx=(4, 12), pady=6)
        HoverButton(top, text='远程控制', icon='remote', icon_size=16, bg='#4B4B4B',
                    hover_bg='#3B3B3B', fg='white', font=FONTS.get('text'),
                    padx=8, pady=4, command=self._control_first).pack(side='right', padx=4, pady=6)
        HoverButton(top, text='连续观看', icon='student_demo', icon_size=16, bg='#4B4B4B',
                    hover_bg='#3B3B3B', fg='white', font=FONTS.get('text'),
                    padx=8, pady=4, command=self._view_first).pack(side='right', padx=4, pady=6)
        HoverButton(top, text='刷新画面', icon='window', icon_size=16, bg='#4B4B4B',
                    hover_bg='#3B3B3B', fg='white', font=FONTS.get('text'),
                    padx=8, pady=4, command=self.request_all).pack(side='right', padx=4, pady=6)
        self.grid_frame = tk.Frame(self, bg='#5C5C5C')
        self.grid_frame.pack(fill='both', expand=True, padx=10, pady=10)
        self._build_tiles()
        self.bind('<Escape>', lambda e: self.close())
        w = min(1180, max(720, 520 * min(2, max(1, len(sips)))))
        h = min(800, max(520, 440 * ((len(sips) + 1) // 2 if len(sips) > 1 else 1)))
        _center_window(self, app.root, w, h)
        self.after(150, self.request_all)
        self.after(250, self._poll)

    def _build_tiles(self):
        n = len(self.sips)
        cols = 1 if n <= 1 else (2 if n <= 4 else 3)
        rows = max(1, (n + cols - 1) // cols)
        for c in range(cols):
            self.grid_frame.grid_columnconfigure(c, weight=1, uniform='mon')
        for r in range(rows):
            self.grid_frame.grid_rowconfigure(r, weight=1, uniform='mon')
        for idx, sip in enumerate(self.sips):
            r, c = divmod(idx, cols)
            info = next((i for s, _, i in self.app.students_snapshot if s == sip), {})
            name = info.get('name') or sip
            tile = tk.Frame(self.grid_frame, bg='#3A3A3A',
                            highlightbackground='#8B8B8B', highlightthickness=1)
            tile.grid(row=r, column=c, sticky='nsew', padx=5, pady=5)
            img_lbl = tk.Label(tile, bg='#2A2A2A', fg='#C4C4C4',
                               text='正在等待学生屏幕预览…\n（已发送预览请求）',
                               font=FONTS.get('body'), justify='center')
            img_lbl.pack(fill='both', expand=True)
            footer = tk.Frame(tile, bg='#3A3A3A', height=28)
            footer.pack(fill='x')
            footer.pack_propagate(False)
            tk.Label(footer, text=f'{name}  ·  {sip}', bg='#3A3A3A', fg='white',
                     font=FONTS.get('text')).pack(side='left', padx=8)
            status = tk.Label(footer, text='等待画面...', bg='#3A3A3A',
                              fg='#BFBFBF', font=FONTS.get('small'))
            status.pack(side='right', padx=8)
            img_lbl.bind('<Double-Button-1>',
                         lambda e, s=sip: self.app.start_view_for(s))
            self.tiles[sip] = {
                'frame': tile, 'image_label': img_lbl, 'status': status,
                'mtime': None, 'photo': None, 'shown_path': None,
            }

    def on_selection_changed(self):
        pass

    def request_all(self):
        if self.closed:
            return
        sips = [s for s in self.sips if s in students]
        if not sips:
            return
        for sip in sips:
            tile = self.tiles.get(sip)
            if tile:
                tile['status'].configure(text='请求中...')
        def job():
            for sip in sips:
                if self.closed:
                    return
                try:
                    request_preview(sip)
                except Exception as e:
                    logger.warning('[监视] 请求 %s 预览失败：%s', sip, e)
                time.sleep(0.05)
        self.app._run_async(job, label='监视预览请求')

    def _poll(self):
        if self.closed:
            return
        for sip, tile in self.tiles.items():
            self._refresh_tile(sip, tile)
        self._poll_id = self.after(800, self._poll)

    def _latest_preview(self, sip):
        base = sip.replace('.', '_')
        files = [f for f in glob.glob(os.path.join(LOG_DIR, f'preview_{base}_*_fixed.jpg'))
                 if os.path.isfile(f)]
        if not files:
            return None, None
        latest = max(files, key=lambda p: os.path.getmtime(p))
        return latest, os.path.getmtime(latest)

    def _refresh_tile(self, sip, tile):
        try:
            path, mtime = self._latest_preview(sip)
            if path is None:
                return
            if tile['shown_path'] == path and tile['mtime'] == mtime:
                return
            with Image.open(path) as im:
                im = im.convert('RGB')
                lw = max(200, tile['image_label'].winfo_width() - 8)
                lh = max(160, tile['image_label'].winfo_height() - 8)
                im = ImageOps.contain(im, (lw, lh), Image.LANCZOS)
                photo = ImageTk.PhotoImage(im.copy())
            tile['photo'] = photo
            tile['image_label'].configure(image=photo, text='')
            tile['mtime'] = mtime
            tile['shown_path'] = path
            ts = datetime.datetime.fromtimestamp(mtime).strftime('%H:%M:%S')
            tile['status'].configure(text=f'画面更新 {ts}')
        except Exception as e:
            try:
                tile['status'].configure(text='画面读取失败')
            except Exception:
                pass
            logger.debug('[监视] 读取预览失败 %s: %s', sip, e)

    def _first_sip(self):
        for sip in self.sips:
            if sip in students:
                return sip
        return None

    def _view_first(self):
        sip = self._first_sip()
        if sip:
            self.app.start_view_for(sip)

    def _control_first(self):
        sip = self._first_sip()
        if sip:
            self.app.start_control_for(sip)

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            if self._poll_id is not None:
                self.after_cancel(self._poll_id)
        except Exception:
            pass
        try:
            self.destroy()
        except Exception:
            pass
        if getattr(self.app, 'monitor_window', None) is self:
            self.app.monitor_window = None


class RemoteCommandWindow(tk.Toplevel):
    """远程命令窗口：远程运行、打开网址/文件、进程/窗口管理、电源、学生信息。"""

    def __init__(self, app, tab='run', initial_sips=None):
        super().__init__(app.root)
        self.app = app
        self.closed = False
        self._poll_id = None
        self._list_sig = None
        self._info_sig = None
        self._items = {}
        self.tab_key = tab if tab in ('run', 'proc', 'power', 'info') else 'run'
        sips = [s for s in (initial_sips or app.target_sips())
                if any(s == x for x, _, _ in app.students_snapshot)]
        if not sips:
            sips = app.target_sips()
        self.targets = sips
        self.sip = sips[0] if sips else None
        self.configure(bg='#F0F0F0')
        self.title('远程命令 - ' + APP_TITLE)
        self.protocol('WM_DELETE_WINDOW', self.close)
        try:
            self.transient(app.root)
        except Exception:
            pass
        header = tk.Frame(self, bg=C_WHITE)
        header.pack(fill='x')
        tk.Label(header, text='远程命令', bg=C_WHITE, fg='#2B4C6F',
                 font=FONTS.get('heading')).pack(side='left', padx=16, pady=10)
        tk.Label(header, text='向选中的学生机发送远程控制命令',
                 bg=C_WHITE, fg='#8A8F96', font=FONTS.get('small')).pack(side='left', pady=12)
        tk.Frame(self, bg='#DDDDDD', height=1).pack(fill='x')
        target_bar = tk.Frame(self, bg='#F0F0F0')
        target_bar.pack(fill='x', padx=14, pady=(10, 4))
        tk.Label(target_bar, text='目标学生：', bg='#F0F0F0', fg='#333333',
                 font=FONTS.get('body')).pack(side='left')
        labels = []
        for sip in self.targets:
            info = next((i for s, _, i in app.students_snapshot if s == sip), {})
            labels.append(f"{(info.get('name') or sip)}  ({sip})")
        self.combo = ttk.Combobox(target_bar, values=labels, state='readonly',
                                  width=38, font=FONTS.get('body'))
        if labels:
            self.combo.current(0)
        self.combo.pack(side='left', padx=(4, 0))
        self.combo.bind('<<ComboboxSelected>>', self._on_combo)
        # 标签页
        tabbar = tk.Frame(self, bg='#F0F0F0')
        tabbar.pack(fill='x', padx=14, pady=(6, 0))
        self.tab_buttons = {}
        for key, text, icon in (('run', '远程运行 / 打开', 'remote'),
                                ('proc', '进程与窗口', 'window'),
                                ('power', '电源管理', 'clock'),
                                ('info', '学生信息', 'info')):
            btn = HoverButton(tabbar, text=text, icon=icon, icon_size=18,
                              bg='#E8E8E8', hover_bg='#DCEBFA', fg='#444444',
                              font=FONTS.get('body'), padx=12, pady=6,
                              command=lambda k=key: self.switch_tab(k))
            btn.pack(side='left', padx=(0, 4))
            self.tab_buttons[key] = btn
        panel = tk.Frame(self, bg=C_WHITE, highlightbackground='#D5D9DD',
                         highlightthickness=1)
        panel.pack(fill='both', expand=True, padx=14, pady=(0, 8))
        self.panel = panel
        self.panel.grid_rowconfigure(0, weight=1)
        self.panel.grid_columnconfigure(0, weight=1)
        self.frames = {
            'run': self._build_run_tab(),
            'proc': self._build_proc_tab(),
            'power': self._build_power_tab(),
            'info': self._build_info_tab(),
        }
        for frame in self.frames.values():
            frame.grid(row=0, column=0, sticky='nsew')
        # 底部
        bottom = tk.Frame(self, bg='#F0F0F0')
        bottom.pack(fill='x', padx=14, pady=(0, 10))
        HoverButton(bottom, text='关闭', font=FONTS.get('body'), bg='#F0F0F0',
                    hover_bg='#E3EEF8', fg='#444444', padx=18, pady=5,
                    border_color='#AEBBC8', command=self.close).pack(side='right')
        self._center(720, 640)
        self.switch_tab(self.tab_key)
        self.bind('<Escape>', lambda e: self.close())
        self._poll()

    def _on_combo(self, _event=None):
        idx = self.combo.current()
        if 0 <= idx < len(self.targets):
            self.sip = self.targets[idx]
            self._list_sig = None
            self._info_sig = None
            self._poll_once()

    def _build_run_tab(self):
        f = tk.Frame(self.panel, bg=C_WHITE)
        pad = tk.Frame(f, bg=C_WHITE)
        pad.pack(fill='both', expand=True, padx=20, pady=16)
        tk.Label(pad, text='打开网址或文件', bg=C_WHITE, fg='#2B4C6F',
                 font=FONTS.get('body_b')).pack(anchor='w')
        row = tk.Frame(pad, bg=C_WHITE)
        row.pack(fill='x', pady=(6, 2))
        self.url_var = tk.StringVar()
        entry = tk.Entry(row, textvariable=self.url_var, font=FONTS.get('body'))
        _style_entry(entry)
        entry.pack(side='left', fill='x', expand=True, ipady=4, padx=(0, 8))
        HoverButton(row, text='打开', font=FONTS.get('body'), bg='#F7FBFF',
                    hover_bg=C_BLUE_LIGHT, fg='#1F5FA8', padx=18, pady=5,
                    border_color='#7AA7D4', command=self._open_url).pack(side='left')
        tk.Label(pad, text='通过 ShellExecute 在学生机打开网址；也可填写学生机上的文件路径',
                 bg=C_WHITE, fg='#8A8F96', font=FONTS.get('small')).pack(anchor='w')
        tk.Frame(pad, bg='#E9ECEF', height=1).pack(fill='x', pady=16)
        tk.Label(pad, text='运行程序', bg=C_WHITE, fg='#2B4C6F',
                 font=FONTS.get('body_b')).pack(anchor='w')
        tk.Label(pad, text='程序路径（学生机上的本地路径）', bg=C_WHITE, fg='#666666',
                 font=FONTS.get('small')).pack(anchor='w', pady=(6, 2))
        self.path_var = tk.StringVar()
        entry = tk.Entry(pad, textvariable=self.path_var, font=FONTS.get('body'))
        _style_entry(entry)
        entry.pack(fill='x', ipady=4)
        tk.Label(pad, text='启动参数（可留空）', bg=C_WHITE, fg='#666666',
                 font=FONTS.get('small')).pack(anchor='w', pady=(10, 2))
        self.args_var = tk.StringVar()
        entry = tk.Entry(pad, textvariable=self.args_var, font=FONTS.get('body'))
        _style_entry(entry)
        entry.pack(fill='x', ipady=4)
        row = tk.Frame(pad, bg=C_WHITE)
        row.pack(fill='x', pady=(12, 2))
        tk.Label(row, text='窗口显示：', bg=C_WHITE, fg='#333333',
                 font=FONTS.get('body')).pack(side='left')
        self.show_var = tk.StringVar(value='正常')
        combo = ttk.Combobox(row, textvariable=self.show_var, state='readonly',
                             width=10, font=FONTS.get('body'),
                             values=('正常', '最小化', '最大化'))
        combo.pack(side='left', padx=(4, 12))
        HoverButton(row, text='运行', icon='remote', icon_size=18,
                    font=FONTS.get('body'), bg='#F7FBFF', hover_bg=C_BLUE_LIGHT,
                    fg='#1F5FA8', padx=18, pady=5, border_color='#7AA7D4',
                    command=self._run_program).pack(side='left')
        tk.Label(pad, text='路径必须指向学生机上的可执行文件；含空格可直接填写完整路径',
                 bg=C_WHITE, fg='#8A8F96', font=FONTS.get('small')).pack(anchor='w', pady=(8, 0))
        return f

    def _build_proc_tab(self):
        f = tk.Frame(self.panel, bg=C_WHITE)
        pad = tk.Frame(f, bg=C_WHITE)
        pad.pack(fill='both', expand=True, padx=16, pady=12)
        row = tk.Frame(pad, bg=C_WHITE)
        row.pack(fill='x', pady=(0, 8))
        HoverButton(row, text='获取进程列表', font=FONTS.get('text'), bg='#F7FBFF',
                    hover_bg=C_BLUE_LIGHT, fg='#1F5FA8', padx=10, pady=4,
                    border_color='#7AA7D4',
                    command=lambda: self._request_info(2)).pack(side='left', padx=(0, 6))
        HoverButton(row, text='获取窗口列表', font=FONTS.get('text'), bg='#F7FBFF',
                    hover_bg=C_BLUE_LIGHT, fg='#1F5FA8', padx=10, pady=4,
                    border_color='#7AA7D4',
                    command=lambda: self._request_info(1)).pack(side='left', padx=(0, 6))
        HoverButton(row, text='刷新显示', font=FONTS.get('text'), bg='#F0F0F0',
                    hover_bg='#E3EEF8', fg='#444444', padx=10, pady=4,
                    border_color='#C9D3DD',
                    command=self._force_refresh_lists).pack(side='left')
        tree_wrap = tk.Frame(pad, bg=C_WHITE)
        tree_wrap.pack(fill='both', expand=True)
        self.tree = ttk.Treeview(tree_wrap, columns=('kind', 'id', 'name'),
                                 show='headings', height=14)
        self.tree.heading('kind', text='类型')
        self.tree.heading('id', text='ID')
        self.tree.heading('name', text='名称')
        self.tree.column('kind', width=80, anchor='center', stretch=False)
        self.tree.column('id', width=110, anchor='w', stretch=False)
        self.tree.column('name', width=360, anchor='w')
        scroll = ttk.Scrollbar(tree_wrap, orient='vertical', command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        self.tree.pack(side='left', fill='both', expand=True)
        row2 = tk.Frame(pad, bg=C_WHITE)
        row2.pack(fill='x', pady=(8, 0))
        self.force_var = tk.BooleanVar(value=True)
        CheckBox(row2, self.app, '强制结束（force=1）', variable=self.force_var).pack(side='left')
        HoverButton(row2, text='结束选中项', font=FONTS.get('text'), bg='#FFF6F5',
                    hover_bg='#FBE3E1', fg='#B33A34', padx=12, pady=4,
                    border_color='#E3B0AC', command=self._kill_selected).pack(side='right')
        tk.Label(pad, text='提示：点击“获取进程列表/窗口列表”后，学生端上报的数据会显示在此；'
                           '结束操作无确认回包，可再次获取列表验证。',
                 bg=C_WHITE, fg='#8A8F96', font=FONTS.get('small'),
                 justify='left', wraplength=620).pack(anchor='w', pady=(6, 0))
        return f

    def _build_power_tab(self):
        f = tk.Frame(self.panel, bg=C_WHITE)
        pad = tk.Frame(f, bg=C_WHITE)
        pad.pack(fill='both', expand=True, padx=20, pady=16)
        tk.Label(pad, text='远程关机 / 重启', bg=C_WHITE, fg='#2B4C6F',
                 font=FONTS.get('body_b')).pack(anchor='w')
        tk.Label(pad, text='倒计时为 0 时表示立即强制关机/重启；大于 0 时学生端会弹出倒计时提示。',
                 bg=C_WHITE, fg='#8A8F96', font=FONTS.get('small'),
                 justify='left', wraplength=600).pack(anchor='w', pady=(4, 12))
        row = tk.Frame(pad, bg=C_WHITE)
        row.pack(fill='x', pady=4)
        tk.Label(row, text='倒计时（秒）：', bg=C_WHITE, font=FONTS.get('body')).pack(side='left')
        self.delay_var = tk.StringVar(value='0')
        spin = tk.Spinbox(row, from_=0, to=86400, textvariable=self.delay_var,
                          width=8, font=FONTS.get('body'), relief='flat',
                          bg='#F7F9FB', highlightthickness=1,
                          highlightbackground='#C9D3DD', highlightcolor=C_BLUE)
        spin.pack(side='left', padx=(4, 0))
        row = tk.Frame(pad, bg=C_WHITE)
        row.pack(fill='x', pady=(10, 4))
        tk.Label(row, text='提示文字（可留空）：', bg=C_WHITE, font=FONTS.get('body')).pack(side='left')
        self.prompt_var = tk.StringVar()
        entry = tk.Entry(row, textvariable=self.prompt_var, font=FONTS.get('body'))
        _style_entry(entry)
        entry.pack(side='left', fill='x', expand=True, padx=(4, 0), ipady=4)
        row = tk.Frame(pad, bg=C_WHITE)
        row.pack(fill='x', pady=(18, 0))
        HoverButton(row, text='关机', icon='stop', icon_size=18, font=FONTS.get('body'),
                    bg='#FFF6F5', hover_bg='#FBE3E1', fg='#B33A34', padx=22, pady=6,
                    border_color='#E3B0AC',
                    command=lambda: self._power(False)).pack(side='left', padx=(0, 10))
        HoverButton(row, text='重启', icon='clock', icon_size=18, font=FONTS.get('body'),
                    bg='#F7FBFF', hover_bg=C_BLUE_LIGHT, fg='#1F5FA8', padx=22, pady=6,
                    border_color='#7AA7D4',
                    command=lambda: self._power(True)).pack(side='left')
        tk.Label(pad, text='此操作会真实通知学生机执行关机或重启，请谨慎使用。',
                 bg=C_WHITE, fg='#B0701A', font=FONTS.get('small')).pack(anchor='w', pady=(16, 0))
        return f

    def _build_info_tab(self):
        f = tk.Frame(self.panel, bg=C_WHITE)
        pad = tk.Frame(f, bg=C_WHITE)
        pad.pack(fill='both', expand=True, padx=16, pady=12)
        row = tk.Frame(pad, bg=C_WHITE)
        row.pack(fill='x', pady=(0, 8))
        HoverButton(row, text='请求刷新学生信息', font=FONTS.get('text'), bg='#F7FBFF',
                    hover_bg=C_BLUE_LIGHT, fg='#1F5FA8', padx=10, pady=4,
                    border_color='#7AA7D4',
                    command=lambda: self._request_info(0)).pack(side='left', padx=(0, 6))
        HoverButton(row, text='刷新显示', font=FONTS.get('text'), bg='#F0F0F0',
                    hover_bg='#E3EEF8', fg='#444444', padx=10, pady=4,
                    border_color='#C9D3DD',
                    command=self._force_refresh_info).pack(side='left')
        self.info_text = tk.Text(pad, bd=0, highlightthickness=1,
                                 highlightbackground='#D5D9DD', bg='#F9FBFD',
                                 fg='#333333', font=FONTS.get('body'), height=17,
                                 padx=12, pady=10, wrap='word', state='disabled',
                                 cursor='arrow', selectbackground='#CDE4FA')
        self.info_text.pack(fill='both', expand=True)
        tk.Label(pad, text='学生信息通过 MESS 异步上报，点击“请求刷新学生信息”后稍候片刻即可看到结果。',
                 bg=C_WHITE, fg='#8A8F96', font=FONTS.get('small')).pack(anchor='w', pady=(6, 0))
        return f

    def _center(self, width, height):
        _center_window(self, self.app.root, width, height)

    def switch_tab(self, key):
        self.tab_key = key
        for k, btn in self.tab_buttons.items():
            active = (k == key)
            btn.set_bg('#DCEBFA' if active else '#E8E8E8',
                       '#CFE7FA' if active else '#DCEBFA')
            btn.configure(fg='#1F5FA8' if active else '#444444')
        for k, frame in self.frames.items():
            if k == key:
                frame.tkraise()
        self._poll_once()

    def _poll(self):
        if self.closed:
            return
        try:
            self._poll_once()
        except Exception:
            logger.debug('[远程命令] 轮询异常：%s', _traceback.format_exc())
        self._poll_id = self.after(700, self._poll)

    def _poll_once(self):
        self._refresh_lists()
        self._refresh_info()

    def _request_info(self, rtype):
        if not self.sip:
            OfficialDialog.alert(self, '没有可操作的学生，请确认学生端在线。', kind='info')
            return
        logger.info('[界面] 请求学生信息：%s（rtype=%d）', self.sip, rtype)
        self.app._run_async(request_info, self.sip, rtype, label='请求学生信息')

    def _force_refresh_lists(self):
        self._list_sig = None
        self._refresh_lists()

    def _force_refresh_info(self):
        self._info_sig = None
        self._refresh_info()

    def _refresh_lists(self):
        if not self.sip:
            return
        st = students.get(self.sip) if isinstance(students, dict) else None
        if not isinstance(st, dict):
            procs, wins = [], []
        else:
            procs = list(st.get('processes') or [])
            wins = list(st.get('windows') or [])
        sig = (self.sip, tuple(procs), tuple(wins))
        if sig == self._list_sig:
            return
        self._list_sig = sig
        try:
            for iid in self.tree.get_children():
                self.tree.delete(iid)
            self._items = {}
            idx = 0
            for pid, name in procs:
                iid = f'i{idx}'
                idx += 1
                self.tree.insert('', 'end', iid=iid, values=('进程', str(pid), name))
                self._items[iid] = ('pid', pid, name)
            for hwnd, title in wins:
                iid = f'i{idx}'
                idx += 1
                self.tree.insert('', 'end', iid=iid,
                                 values=('窗口', f'0x{hwnd:08X}', title))
                self._items[iid] = ('hwnd', hwnd, title)
        except Exception:
            pass

    def _refresh_info(self):
        if not hasattr(self, 'info_text'):
            return
        if not self.sip:
            self._set_info_text('没有可操作的学生')
            return
        st = students.get(self.sip) if isinstance(students, dict) else None
        info = (st or {}).get('info') if isinstance(st, dict) else None
        procs = (st or {}).get('processes') if isinstance(st, dict) else None
        wins = (st or {}).get('windows') if isinstance(st, dict) else None
        sig = (self.sip, tuple(sorted((info or {}).items())),
               len(procs or []), len(wins or []))
        if sig == self._info_sig:
            return
        self._info_sig = sig
        if not info:
            self._set_info_text(
                '尚未收到该学生的系统信息。\n\n'
                '点击上方的“请求刷新学生信息”，学生端上报后会自动显示在这里。\n'
                '如果学生未响应，请确认学生端在线并处于同一网络。')
            return
        lines = [
            f"学生 IP：{self.sip}",
            f"计算机名：{info.get('name') or '—'}",
            f"登录用户：{info.get('user') or '—'}",
            f"MAC 地址：{info.get('mac') or '—'}",
            f"操作系统：{info.get('os') or '—'}  {info.get('osver') or ''}",
            f"CPU 厂商：{info.get('cpu_vendor') or '—'}",
            f"CPU 型号：{info.get('cpu_model') or '—'}",
            f"内存大小：{info.get('mem') or '—'}",
            '',
            f"已收集进程数：{len(procs or [])}",
            f"已收集窗口数：{len(wins or [])}",
        ]
        self._set_info_text('\n'.join(lines))

    def _set_info_text(self, text):
        try:
            self.info_text.configure(state='normal')
            self.info_text.delete('1.0', 'end')
            self.info_text.insert('1.0', text)
            self.info_text.configure(state='disabled')
        except Exception:
            pass

    def _open_url(self):
        url = self.url_var.get().strip()
        if not url:
            OfficialDialog.alert(self, '请输入要打开的网址或文件路径。', kind='info')
            return
        if not self.sip:
            return
        sip = self.sip
        logger.info('[界面] 打开网址/文件 -> %s：%s', sip, url)
        self.app._run_async(send_open_url, sip, url, label='打开网址/文件')

    def _run_program(self):
        path = self.path_var.get().strip().strip('"')
        if not path:
            OfficialDialog.alert(self, '请输入学生机上的程序路径。', kind='info')
            return
        args = self.args_var.get().strip()
        show = {'正常': 0, '最小化': 1, '最大化': 2}.get(self.show_var.get(), 0)
        sip = self.sip
        logger.info('[界面] 远程运行 -> %s：%s %s', sip, path, args)
        self.app._run_async(send_run_program, sip, path, args, show, 1,
                            label='远程运行程序')

    def _kill_selected(self):
        sel = self.tree.selection()
        if not sel:
            OfficialDialog.alert(self, '请先在列表中选中要结束的进程或窗口。', kind='info')
            return
        if not self.sip:
            return
        sip = self.sip
        force = bool(self.force_var.get())
        items = [self._items.get(iid) for iid in sel if self._items.get(iid)]
        if not items:
            return
        desc = '、'.join(f"{'进程' if k == 'pid' else '窗口'} {name}" for k, _id, name in items[:3])
        if len(items) > 3:
            desc += f' 等 {len(items)} 项'
        if not OfficialDialog.confirm(
                self, f'确定要结束学生机 {sip} 上的 {desc} 吗？\n'
                      f'{"将强制结束（force=1）" if force else "将先尝试温和关闭（force=0）"}。',
                kind='question'):
            return
        logger.info('[界面] 结束 %s 上的 %s（force=%s）', sip, desc, force)
        def job():
            for kind, raw_id, _name in items:
                if kind == 'pid':
                    send_kill(sip, pid=int(raw_id), force=1 if force else 0)
                else:
                    send_kill(sip, hwnd=int(raw_id), force=1 if force else 0)
                time.sleep(0.05)
        self.app._run_async(job, label='结束进程/应用')

    def _power(self, reboot):
        if not self.sip:
            return
        sip = self.sip
        try:
            delay = int(str(self.delay_var.get()).strip() or '0')
            if delay < 0 or delay > 86400:
                raise ValueError
        except ValueError:
            OfficialDialog.alert(self, '倒计时必须是 0 到 86400 之间的整数秒。', kind='error')
            return
        text = self.prompt_var.get().strip() or None
        action = '重启' if reboot else '关机'
        if delay == 0:
            desc = f'立即强制{action}'
        else:
            desc = f'{delay} 秒后{action}' + (f'（提示：{text}）' if text else '')
        if not OfficialDialog.confirm(
                self, f'确定要向学生机 {sip} 发送{action}命令吗？\n{desc}。\n\n'
                      '学生机将真实执行该操作。', kind='question'):
            return
        logger.info('[界面] 远程%s -> %s（倒计时=%d，提示=%s）', action, sip, delay, text)
        self.app._run_async(send_shutdown, sip, reboot, delay, delay == 0, text,
                            label='远程' + action)

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            if self._poll_id is not None:
                self.after_cancel(self._poll_id)
        except Exception:
            pass
        try:
            self.destroy()
        except Exception:
            pass
        if getattr(self.app, 'remote_window', None) is self:
            self.app.remote_window = None


class ChatWindow(tk.Toplevel):
    """讨论/聊天窗口。"""

    def __init__(self, app, initial_sips=None):
        super().__init__(app.root)
        self.app = app
        self.closed = False
        self._poll_id = None
        self.seen_msgs = len(app.message_log)
        self.initial_sips = [s for s in (initial_sips or []) if s in students]
        self.configure(bg='#F0F0F0')
        self.title('讨论 - ' + APP_TITLE)
        self.protocol('WM_DELETE_WINDOW', self.close)
        try:
            self.transient(app.root)
        except Exception:
            pass
        header = tk.Frame(self, bg=C_WHITE)
        header.pack(fill='x')
        tk.Label(header, text='讨论', bg=C_WHITE, fg='#2B4C6F',
                 font=FONTS.get('heading')).pack(side='left', padx=16, pady=10)
        tk.Label(header, text='向学生发送聊天消息并查看收到的消息',
                 bg=C_WHITE, fg='#8A8F96', font=FONTS.get('small')).pack(side='left', pady=12)
        tk.Frame(self, bg='#DDDDDD', height=1).pack(fill='x')
        bar = tk.Frame(self, bg='#F0F0F0')
        bar.pack(fill='x', padx=14, pady=8)
        tk.Label(bar, text='发送对象：', bg='#F0F0F0', font=FONTS.get('body')).pack(side='left')
        self.choices = [('__selected__', '全部选中学生')]
        for sip, st, info in app.students_snapshot:
            self.choices.append((sip, f"{(info.get('name') or sip)}  ({sip})"))
        self.choice_labels = [label for _sip, label in self.choices]
        self.combo = ttk.Combobox(bar, values=self.choice_labels, state='readonly',
                                  width=36, font=FONTS.get('body'))
        self.combo.current(0)
        if self.initial_sips and len(self.initial_sips) == 1:
            for i, (sip, _label) in enumerate(self.choices):
                if sip == self.initial_sips[0]:
                    self.combo.current(i)
                    break
        self.combo.pack(side='left', padx=(4, 0))
        log_wrap = tk.Frame(self, bg=C_WHITE, highlightbackground='#D5D9DD',
                            highlightthickness=1)
        log_wrap.pack(fill='both', expand=True, padx=14, pady=(0, 8))
        self.log_text = tk.Text(log_wrap, bd=0, highlightthickness=0, wrap='word',
                                bg=C_WHITE, fg='#333333', font=FONTS.get('text'),
                                padx=10, pady=8, state='disabled', cursor='arrow',
                                selectbackground='#CDE4FA')
        scroll = ttk.Scrollbar(log_wrap, orient='vertical',
                               command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        self.log_text.pack(side='left', fill='both', expand=True)
        self.log_text.tag_configure('recv', foreground='#1F7A4D')
        self.log_text.tag_configure('sent', foreground='#2B6CB0')
        self.log_text.tag_configure('info', foreground='#888888')
        for line in list(app.message_log):
            self._append_text(line, 'info')
        bottom = tk.Frame(self, bg='#F0F0F0')
        bottom.pack(fill='x', padx=14, pady=(0, 12))
        self.entry_var = tk.StringVar()
        self.entry = tk.Entry(bottom, textvariable=self.entry_var,
                              font=FONTS.get('body'))
        _style_entry(self.entry)
        self.entry.pack(side='left', fill='x', expand=True, ipady=5, padx=(0, 8))
        self.entry.bind('<Return>', lambda e: self.send())
        HoverButton(bottom, text='发送', icon='chat', icon_size=18,
                    font=FONTS.get('body'), bg='#F7FBFF', hover_bg=C_BLUE_LIGHT,
                    fg='#1F5FA8', padx=18, pady=6, border_color='#7AA7D4',
                    command=self.send).pack(side='left')
        _center_window(self, app.root, 620, 520)
        self.bind('<Escape>', lambda e: self.close())
        self.entry.focus_set()
        self._poll()

    def _append_text(self, line, tag):
        try:
            self.log_text.configure(state='normal')
            self.log_text.insert('end', line + '\n', (tag,))
            self.log_text.configure(state='disabled')
            self.log_text.see('end')
        except Exception:
            pass

    def _poll(self):
        if self.closed:
            return
        try:
            while self.seen_msgs < len(self.app.message_log):
                line = self.app.message_log[self.seen_msgs]
                self.seen_msgs += 1
                tag = 'recv' if '收到' in line else ('sent' if '发送给' in line else 'info')
                self._append_text(line, tag)
        except Exception:
            pass
        self._poll_id = self.after(300, self._poll)

    def _target_sips(self):
        idx = self.combo.current()
        if idx <= 0:
            base = self.initial_sips if self.initial_sips else self.app.target_sips()
            return [s for s in base if s in students]
        if 0 <= idx < len(self.choices):
            sip = self.choices[idx][0]
            return [sip] if sip in students else []
        return []

    def send(self):
        text = self.entry_var.get().strip()
        if not text:
            return
        sips = self._target_sips()
        if not sips:
            OfficialDialog.alert(self, '没有可发送的学生，请确认学生端在线。', kind='info')
            return
        self.entry_var.set('')
        names = ', '.join(sips)
        self.app.append_message(f'发送给 {names}：{text}', 'sent')
        logger.info('[界面] 聊天消息 -> %s：%s', names, text)
        def job():
            for sip in sips:
                send_chat(sip, text)
                time.sleep(0.05)
        self.app._run_async(job, label='发送聊天消息')

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            if self._poll_id is not None:
                self.after_cancel(self._poll_id)
        except Exception:
            pass
        try:
            self.destroy()
        except Exception:
            pass
        if getattr(self.app, 'chat_window', None) is self:
            self.app.chat_window = None


class GroupWindow(tk.Toplevel):
    """分组教学：把选中学生分成若干组，支持整组群发消息与监视。"""

    def __init__(self, app):
        super().__init__(app.root)
        self.app = app
        self.closed = False
        self.groups = []
        self.configure(bg='#F0F0F0')
        self.title('分组教学 - ' + APP_TITLE)
        self.protocol('WM_DELETE_WINDOW', self.close)
        try:
            self.transient(app.root)
        except Exception:
            pass
        header = tk.Frame(self, bg=C_WHITE)
        header.pack(fill='x')
        tk.Label(header, text='分组教学', bg=C_WHITE, fg='#2B4C6F',
                 font=FONTS.get('heading')).pack(side='left', padx=16, pady=10)
        tk.Label(header, text='创建分组后可向整组群发消息或批量监控',
                 bg=C_WHITE, fg='#8A8F96', font=FONTS.get('small')).pack(side='left', pady=12)
        tk.Frame(self, bg='#DDDDDD', height=1).pack(fill='x')
        bar = tk.Frame(self, bg='#F0F0F0')
        bar.pack(fill='x', padx=14, pady=8)
        tk.Label(bar, text='分组数量：', bg='#F0F0F0', font=FONTS.get('body')).pack(side='left')
        self.num_var = tk.StringVar(value='2')
        spin = tk.Spinbox(bar, from_=1, to=8, textvariable=self.num_var, width=5,
                          font=FONTS.get('body'), relief='flat', bg='#F7F9FB',
                          highlightthickness=1, highlightbackground='#C9D3DD',
                          highlightcolor=C_BLUE)
        spin.pack(side='left', padx=(4, 10))
        HoverButton(bar, text='生成分组', icon='groups', icon_size=18,
                    font=FONTS.get('body'), bg='#F7FBFF', hover_bg=C_BLUE_LIGHT,
                    fg='#1F5FA8', padx=14, pady=4, border_color='#7AA7D4',
                    command=self.generate).pack(side='left')
        wrap = tk.Frame(self, bg=C_WHITE, highlightbackground='#D5D9DD',
                        highlightthickness=1)
        wrap.pack(fill='both', expand=True, padx=14, pady=(0, 8))
        self.text = tk.Text(wrap, bd=0, highlightthickness=0, wrap='word',
                            bg=C_WHITE, fg='#333333', font=FONTS.get('body'),
                            padx=12, pady=10, state='disabled', cursor='arrow')
        scroll = ttk.Scrollbar(wrap, orient='vertical', command=self.text.yview)
        self.text.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        self.text.pack(side='left', fill='both', expand=True)
        bottom = tk.Frame(self, bg='#F0F0F0')
        bottom.pack(fill='x', padx=14, pady=(0, 12))
        HoverButton(bottom, text='向分组群发消息', icon='chat', icon_size=18,
                    font=FONTS.get('body'), bg='#F7FBFF', hover_bg=C_BLUE_LIGHT,
                    fg='#1F5FA8', padx=12, pady=5, border_color='#7AA7D4',
                    command=self._chat).pack(side='left', padx=(0, 8))
        HoverButton(bottom, text='监视分组学生', icon='monitor', icon_size=18,
                    font=FONTS.get('body'), bg='#F7FBFF', hover_bg=C_BLUE_LIGHT,
                    fg='#1F5FA8', padx=12, pady=5, border_color='#7AA7D4',
                    command=self._monitor).pack(side='left')
        HoverButton(bottom, text='关闭', font=FONTS.get('body'), bg='#F0F0F0',
                    hover_bg='#E3EEF8', fg='#444444', padx=18, pady=5,
                    border_color='#AEBBC8', command=self.close).pack(side='right')
        _center_window(self, app.root, 620, 520)
        self.bind('<Escape>', lambda e: self.close())
        self.generate()

    def generate(self):
        sips = self.app.target_sips()
        self._sips = sips
        try:
            n = max(1, min(8, int(self.num_var.get())))
        except ValueError:
            n = 2
        self.groups = [[] for _ in range(n)]
        info_map = {s: i for s, _st, i in self.app.students_snapshot}
        for idx, sip in enumerate(sips):
            self.groups[idx % n].append(sip)
        lines = []
        if not sips:
            lines.append('当前没有可分组的学生。')
        for gi, group in enumerate(self.groups):
            label = chr(ord('A') + gi) if gi < 26 else str(gi + 1)
            lines.append(f'第 {label} 组（{len(group)} 人）')
            if not group:
                lines.append('    （空）')
            for sip in group:
                name = (info_map.get(sip) or {}).get('name') or sip
                lines.append(f'    · {name}  ({sip})')
            lines.append('')
        try:
            self.text.configure(state='normal')
            self.text.delete('1.0', 'end')
            self.text.insert('1.0', '\n'.join(lines))
            self.text.configure(state='disabled')
        except Exception:
            pass
        self.app.append_event_now(f'分组教学：已将 {len(sips)} 位学生分为 {n} 组')

    def _chat(self):
        self.app.open_chat(getattr(self, '_sips', None) or None)

    def _monitor(self):
        sips = getattr(self, '_sips', None) or []
        if sips:
            self.app.open_monitor_for(sips)

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            self.destroy()
        except Exception:
            pass
        if getattr(self.app, 'group_window', None) is self:
            self.app.group_window = None


class SettingsWindow(tk.Toplevel):
    """设置窗口：黑屏参数与日志级别。"""

    def __init__(self, app):
        super().__init__(app.root)
        self.app = app
        self.closed = False
        self.configure(bg='#F0F0F0')
        self.title('设置 - ' + APP_TITLE)
        self.protocol('WM_DELETE_WINDOW', self.close)
        try:
            self.transient(app.root)
        except Exception:
            pass
        header = tk.Frame(self, bg=C_WHITE)
        header.pack(fill='x')
        tk.Label(header, text='设置', bg=C_WHITE, fg='#2B4C6F',
                 font=FONTS.get('heading')).pack(side='left', padx=16, pady=10)
        tk.Frame(self, bg='#DDDDDD', height=1).pack(fill='x')
        body = tk.Frame(self, bg=C_WHITE, highlightbackground='#D5D9DD',
                        highlightthickness=1)
        body.pack(fill='both', expand=True, padx=14, pady=(10, 6))
        pad = tk.Frame(body, bg=C_WHITE)
        pad.pack(fill='both', expand=True, padx=16, pady=12)
        tk.Label(pad, text='黑屏与锁定', bg=C_WHITE, fg='#2B4C6F',
                 font=FONTS.get('body_b')).pack(anchor='w')
        self.lock_var = tk.BooleanVar(value=app.lock_input)
        CheckBox(pad, app, '黑屏时锁定学生键盘和鼠标', variable=self.lock_var).pack(anchor='w', pady=(8, 4))
        row = tk.Frame(pad, bg=C_WHITE)
        row.pack(fill='x', pady=4)
        tk.Label(row, text='自动解锁时间（秒，0 = 永久）：', bg=C_WHITE,
                 font=FONTS.get('body')).pack(side='left')
        self.timeout_var = tk.StringVar(value=str(app.blackscreen_timeout))
        spin = tk.Spinbox(row, from_=0, to=86400, textvariable=self.timeout_var,
                          width=8, font=FONTS.get('body'), relief='flat',
                          bg='#F7F9FB', highlightthickness=1,
                          highlightbackground='#C9D3DD', highlightcolor=C_BLUE)
        spin.pack(side='left', padx=(4, 0))
        row = tk.Frame(pad, bg=C_WHITE)
        row.pack(fill='x', pady=4)
        tk.Label(row, text='黑屏提示文字（可留空）：', bg=C_WHITE,
                 font=FONTS.get('body')).pack(side='left')
        self.text_var = tk.StringVar(value=app.blackscreen_text)
        entry = tk.Entry(row, textvariable=self.text_var, font=FONTS.get('body'))
        _style_entry(entry)
        entry.pack(side='left', fill='x', expand=True, padx=(4, 0), ipady=3)
        tk.Frame(pad, bg='#E9ECEF', height=1).pack(fill='x', pady=12)
        tk.Label(pad, text='日志', bg=C_WHITE, fg='#2B4C6F',
                 font=FONTS.get('body_b')).pack(anchor='w')
        fh = get_file_handler()
        debug_on = bool(fh is not None and fh.level <= logging.DEBUG)
        self.debug_var = tk.BooleanVar(value=debug_on)
        CheckBox(pad, app, '在日志文件中记录 DEBUG 详细日志（文件会变大）',
                 variable=self.debug_var).pack(anchor='w', pady=(8, 4))
        tk.Frame(pad, bg='#E9ECEF', height=1).pack(fill='x', pady=12)
        tk.Label(pad, text='网络信息', bg=C_WHITE, fg='#2B4C6F',
                 font=FONTS.get('body_b')).pack(anchor='w')
        info_lines = [
            f'本机地址：{ip}    频道：{CHANNEL_ID}',
            f'主发现：{MCAST}:{PORT}    会话：{SMCAST}:{SPORT}',
            f'远程控制：TCP {TCP_COMM_PORT} / UDP {"随机高位端口" if not CONTROL_PORT else CONTROL_PORT}',
            f'日志目录：{LOG_DIR}',
        ]
        for line in info_lines:
            tk.Label(pad, text=line, bg=C_WHITE, fg='#666666',
                     font=FONTS.get('small'), justify='left',
                     wraplength=510).pack(anchor='w', pady=1)
        bottom = tk.Frame(self, bg='#F0F0F0')
        bottom.pack(fill='x', padx=14, pady=(4, 10))
        HoverButton(bottom, text='打开日志目录', icon='folder', icon_size=18,
                    font=FONTS.get('body'), bg='#F0F0F0', hover_bg='#E3EEF8',
                    fg='#444444', padx=10, pady=5, border_color='#C9D3DD',
                    command=app.open_logs_dir).pack(side='left')
        HoverButton(bottom, text='取消', font=FONTS.get('body'), bg='#F0F0F0',
                    hover_bg='#E3EEF8', fg='#444444', padx=18, pady=5,
                    border_color='#C9D3DD', command=self.close).pack(side='right')
        HoverButton(bottom, text='保存', font=FONTS.get('body'), bg='#F7FBFF',
                    hover_bg=C_BLUE_LIGHT, fg='#1F5FA8', padx=22, pady=5,
                    border_color='#7AA7D4', command=self.save).pack(side='right', padx=(0, 8))
        _center_window(self, app.root, 600, 540)
        self.bind('<Escape>', lambda e: self.close())

    def save(self):
        try:
            timeout = int(str(self.timeout_var.get()).strip() or '0')
            if timeout < 0 or timeout > 86400:
                raise ValueError
        except ValueError:
            OfficialDialog.alert(self, '自动解锁时间必须是 0 到 86400 之间的整数秒。', kind='error')
            return
        self.app.lock_input = bool(self.lock_var.get())
        self.app.blackscreen_timeout = timeout
        self.app.blackscreen_text = self.text_var.get().strip()
        try:
            set_file_log_level(logging.DEBUG if self.debug_var.get() else logging.INFO)
        except Exception:
            pass
        logger.info('[界面] 设置已保存：锁键鼠=%s，自动解锁=%s 秒，提示文字=%s，DEBUG=%s',
                    self.app.lock_input, timeout,
                    repr(self.app.blackscreen_text), self.debug_var.get())
        self.close()

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            self.destroy()
        except Exception:
            pass
        if getattr(self.app, 'settings_window', None) is self:
            self.app.settings_window = None


class HelpWindow(tk.Toplevel):
    """帮助窗口。"""

    HELP_TEXT = """极域课堂管理系统软件 V6.0 2016 豪华版
第三方教师端模拟器 · 图形界面

本界面是 teacher_sim 的图形前端，保留原有 UDP/TCP 协议引擎，
并将命令行操作整合到原版教师端风格的界面中。

【已接入协议的功能】
  · 监控 / 学生演示：屏幕监视窗口（学生端 LANT/TNAL 缩略图）、
    连续观看（TCP/UMSP H.264/JPEG）、远程控制（键鼠输入）。
  · 远程命令：远程运行程序、打开网址/文件、学生信息上报、
    进程列表与结束进程、窗口列表与结束应用、关机/重启。
  · 讨论：向学生发送聊天消息，接收学生消息。
  · 黑屏安静 / 取消黑屏安静：MESS + COMD 双路径黑屏与解锁。
  · 分组教学：在本地对学生分组，并可整组群发消息或监视。
  · 抢答竞赛：按官方 CResponse 事务实现抢答（先抢先得）与问答
    （学生提交答案、按参考答案自动判分），使用 RPAN/RPAA/RPAR 数据包。
  · 共享白板：本地电子白板，支持笔、橡皮、直线、矩形、椭圆、清空、保存
    （尚未实现向学生端的网络共享）。
  · 考试：本地网页考试。教师可创建选择题/判断题/填空题/问答题试卷，
    学生用浏览器访问教师机网址作答；支持自动评分、手动评分和成绩导出。
    不兼容极域官方学生端考试协议，也不读取官方 .qiz 试卷。

【界面演示功能（保留原版按钮与菜单，协议未实现）】
  屏幕广播、语音广播、网络影院、视频直播、调查、
  文件分发、文件收集、共享白板的网络广播。点击后会给出提示，不会发送指令。

【操作提示】
  · 单击学生卡片选择；Ctrl/Command 多选，Shift 连选；右键卡片有快捷菜单。
  · 未选择学生时，快捷动作默认作用于所有已登录学生。
  · 双击学生卡片打开该学生的屏幕监视。
  · 标题栏右侧：︾ 折叠/展开右侧面板，齿轮设置，? 帮助，—/□/× 窗口控制。
  · F11 最大化/还原，Ctrl+Q 退出，Esc 关闭下拉菜单或当前子窗口。
  · 白板中点击“共享白板”按钮或“返回主界面”可回到主界面。

【环境变量】（与原脚本一致）
  TEACHER_IP          指定教师机 IP
  TEACHER_CHANNEL     频道号 1~32（默认 1）
  TEACHER_PEER_IP     指定直连学生 IP（组播不可达时尝试）
  TEACHER_NETWORK     限定使用的 IPv4 网段，如 192.168.2.0/24
  TEACHER_NAME        教师名称
  TEACHER_TCP_PORT    学生端连续观看端口（默认 4806）
  TEACHER_CONTROL_PORT  远控接收端口（默认 0=随机）
  TEACHER_CONTROL_MODE  0=Share 1=Monitor 2=Control Student（默认 2）
  TEACHER_VIEW_DUMP=1 保存连续观看 H.264 裸流

【网络与防火墙】
  教师端使用 UDP 4705（主发现）与会话组播端口 5000 + 频道×0x200；
  连续观看使用 TCP 4806（可在命令/环境变量中调整）。
  Windows 首次运行请允许 Python 通过防火墙，确保与学生端同一二层网络。

【文件位置】
  日志：logs/teacher_sim.log
  学生屏幕预览图：logs/preview_<IP>_*.jpg
  连续观看画面：logs/teacher_remote_view/
  点击“打开日志目录”可直接打开。

【软件激活】
  首次启动必须输入激活码并通过联网验证，验证成功后才显示主界面并可正常使用全部功能。
  未激活、验证失败、网络不可用或激活被管理员撤销时，只显示激活窗口，主界面不可用；
  关闭激活窗口会退出程序。每次启动都会在线验证。
  当前版本的屏幕广播协议本身仍未实现，激活后点击屏幕广播仍会提示未实现。

【免责声明】
  本项目为独立第三方研究项目，与极域 / Mythware 官方无隶属、合作、授权或背书关系；
  相关商标、软件著作权与界面设计权归各自权利人所有。
  仅限在取得设备所有人、课堂/网络管理者及所有受影响使用者明确同意的环境中，用于
  合法授权的教学、协议学习与安全研究；严禁未经授权的监控、控制、干扰、作弊或
  侵犯隐私。软件按“现状”提供，不保证功能完整、兼容或无错误；使用风险由使用者
  自行承担。完整声明见项目目录中的 DISCLAIMER.md。
"""

    def __init__(self, app):
        super().__init__(app.root)
        self.app = app
        self.closed = False
        self.configure(bg='#F0F0F0')
        self.title('帮助 - ' + APP_TITLE)
        self.protocol('WM_DELETE_WINDOW', self.close)
        try:
            self.transient(app.root)
        except Exception:
            pass
        header = tk.Frame(self, bg=C_WHITE)
        header.pack(fill='x')
        tk.Label(header, text='帮助', bg=C_WHITE, fg='#2B4C6F',
                 font=FONTS.get('heading')).pack(side='left', padx=16, pady=10)
        tk.Frame(self, bg='#DDDDDD', height=1).pack(fill='x')
        wrap = tk.Frame(self, bg=C_WHITE, highlightbackground='#D5D9DD',
                        highlightthickness=1)
        wrap.pack(fill='both', expand=True, padx=14, pady=10)
        text = tk.Text(wrap, bd=0, highlightthickness=0, wrap='word',
                       bg=C_WHITE, fg='#333333', font=FONTS.get('body'),
                       padx=16, pady=12, spacing1=2, spacing3=2, cursor='arrow',
                       selectbackground='#CDE4FA')
        scroll = ttk.Scrollbar(wrap, orient='vertical', command=text.yview)
        text.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        text.pack(side='left', fill='both', expand=True)
        text.insert('1.0', self.HELP_TEXT)
        text.configure(state='disabled')
        bottom = tk.Frame(self, bg='#F0F0F0')
        bottom.pack(fill='x', padx=14, pady=(0, 12))
        HoverButton(bottom, text='打开日志目录', icon='folder', icon_size=18,
                    font=FONTS.get('body'), bg='#F0F0F0', hover_bg='#E3EEF8',
                    fg='#444444', padx=10, pady=5, border_color='#C9D3DD',
                    command=app.open_logs_dir).pack(side='left')
        HoverButton(bottom, text='关闭', font=FONTS.get('body'), bg='#F7FBFF',
                    hover_bg=C_BLUE_LIGHT, fg='#1F5FA8', padx=24, pady=5,
                    border_color='#7AA7D4', command=self.close).pack(side='right')
        _center_window(self, app.root, 740, 640)
        self.bind('<Escape>', lambda e: self.close())

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            self.destroy()
        except Exception:
            pass
        if getattr(self.app, 'help_window', None) is self:
            self.app.help_window = None


# -------------------- 抢答竞赛 / 问答（CResponse 协议） --------------------
# 协议依据：官方 LibBaseTrans.dll 中 CResponseTransaction / CResponseClientTransaction
# 以及 LibResponse.dll 的固定事务 GUID、RPAN/RPAA/RPAR 数据包结构。
RESPONSE_GUID = bytes.fromhex('cb28ae054d26524eb6d9429a649dd40e')
RESP_ANNOUNCE = 0x5250414E   # RPAN 教师 -> 学生
RESP_ANSWER = 0x52504141     # RPAA 学生 -> 教师
RESP_ANSWER_RET = 0x52504152  # RPAR 教师 -> 学生
RESPONSE_SERVER = None


def _resp_u32_pad_wstr(text, char_count):
    raw = (text or '').encode('utf-16-le')[:char_count * 2]
    return raw + b'\x00' * (char_count * 2 - len(raw))


def _resp_tx_packet(magic, body):
    return struct.pack('<III', magic, 0x10000, len(body)) + RESPONSE_GUID + body


class ResponseServer:
    """抢答/问答服务器：对应官方 CResponseTransaction。

    状态值与官方一致：0 空闲、1 准备、2 思考、3 可作答/抢答、4 有人抢答成功、5 本轮结束。
    mode 与官方 BeginNewQuestion/OnReceiveComplete 判定一致：0=抢答，1=学生输入答案。
    """

    IDLE, READY, THINK, ANSWERING, BUZZED, FINISHED = 0, 1, 2, 3, 4, 5

    def __init__(self, app):
        self.app = app
        self.lock = threading.RLock()
        self.state = self.IDLE
        self.round = 0
        self.mode = 0
        self.think_total = 0
        self.answer_total = 0
        self.answer_text = ''
        self.case_sensitive = False
        self.think_start = 0.0
        self.answer_start = 0.0
        self.answerer_id = None
        self.answerer_sip = None
        self.answerer_name = ''
        self.awarded = False
        self.answered = {}
        self.member_ids = {}
        self.member_sips = []
        self.broadcast_all = True
        self.events = []
        self._last_emit = 0.0
        self._timeout_reported = False
        self._stop_flag = False
        self._timer_started = False

    # ---------- 事件与发送 ----------
    def _event(self, text):
        ts = datetime.datetime.now().strftime('%H:%M:%S')
        self.events.append(f'{ts}  {text}')
        if len(self.events) > 300:
            del self.events[:100]
        logger.info('[抢答] %s', text)

    def _send_announce(self, packet):
        targets_sent = 0
        if self.broadcast_all:
            for target in MAIN_ANNOUNCE_TARGETS:
                try:
                    sock.sendto(packet, target)
                    targets_sent += 1
                except OSError:
                    pass
            for target in SESSION_ANNOUNCE_TARGETS:
                try:
                    sock2.sendto(packet, target)
                    targets_sent += 1
                except OSError:
                    pass
        for sip in self.member_sips:
            for out_sock, port in ((sock, PORT), (sock2, SPORT)):
                try:
                    out_sock.sendto(packet, (sip, port))
                    targets_sent += 1
                except OSError:
                    pass
        return targets_sent

    def _send_unicast(self, sip, packet):
        for out_sock, port in ((sock, PORT), (sock2, SPORT)):
            try:
                out_sock.sendto(packet, (sip, port))
            except OSError:
                pass

    def _build_announce(self):
        now = time.monotonic()
        state = self.state
        think_elapsed = 0
        answer_elapsed = 0
        answer_total = 0
        if state == self.THINK:
            think_elapsed = int(max(0.0, now - self.think_start) * 1000)
        if state == self.BUZZED or (state == self.ANSWERING and self.mode == 1):
            answer_total = self.answer_total
            if self.answer_start:
                answer_elapsed = int(max(0.0, now - self.answer_start) * 1000)
        flags = 2 if self.awarded else 0
        answerer_raw = b'\x00\x00\x00\x00'
        name_raw = b'\x00' * 64
        if state in (self.BUZZED, self.FINISHED) and self.answerer_id is not None:
            answerer_raw = self.answerer_id
            name_raw = _resp_u32_pad_wstr(self.answerer_name, 32)
        body = struct.pack('<IIIIIIII', state, self.round, self.mode,
                           self.think_total if state == self.THINK else 0,
                           think_elapsed, answer_total, answer_elapsed, flags)
        body += answerer_raw + name_raw + socket.inet_aton(ip)
        if len(body) != 0x68:
            body = body[:0x68].ljust(0x68, b'\x00')
        return _resp_tx_packet(RESP_ANNOUNCE, body)

    def _emit_announce(self):
        self._last_emit = time.monotonic()
        return self._send_announce(self._build_announce())

    def _send_answer_ret(self, member_id, correct):
        sip = self.member_ids.get(member_id)
        if not sip:
            return
        body = struct.pack('<III', self.round, self.mode, 1 if correct else 0)
        self._send_unicast(sip, _resp_tx_packet(RESP_ANSWER_RET, body))

    # ---------- 控制 ----------
    def _ensure_timer(self):
        if self._timer_started:
            return
        self._timer_started = True
        threading.Thread(target=self._timer_loop, name='response-timer', daemon=True).start()

    def start_round(self, mode, think_sec, answer_sec, answer_text, case_sensitive):
        sips = self.app.target_sips()
        if not sips:
            return False
        snapshot = {s: i for s, _st, i in self.app.students_snapshot}
        all_sips = [s for s, _st, _i in self.app.students_snapshot]
        with self.lock:
            self.member_sips = list(sips)
            self.member_ids = {}
            for sip in sips:
                try:
                    mid = socket.inet_aton(sip)
                except OSError:
                    continue
                info = snapshot.get(sip) or {}
                self.member_ids[mid] = sip
            self.broadcast_all = (set(sips) == set(all_sips))
            self.round += 1
            self.mode = int(mode)
            self.think_total = int(think_sec)
            self.answer_total = int(answer_sec)
            self.answer_text = (answer_text or '').strip()
            self.case_sensitive = bool(case_sensitive)
            self.answered = {}
            self.answerer_id = None
            self.answerer_sip = None
            self.answerer_name = ''
            self.awarded = False
            self._timeout_reported = False
            now = time.monotonic()
            self.think_start = now
            self.answer_start = 0.0
            # 阶段 1：准备
            self.state = self.READY
            self._emit_announce()
            # 阶段 2/3：思考或直接进入作答/抢答
            if self.think_total > 0:
                self.state = self.THINK
            else:
                self.state = self.ANSWERING
                if self.mode == 1:
                    self.answer_start = now
            self._emit_announce()
            self._event('第 %d 轮开始：%s，思考 %d 秒 / 答题 %d 秒，对象 %d 人' % (
                self.round, '问答' if self.mode == 1 else '抢答',
                self.think_total, self.answer_total, len(sips)))
            self._ensure_timer()
        return True

    def next_round(self):
        with self.lock:
            if self.round == 0:
                return False
            self.state = self.READY
            self.answerer_id = None
            self.answerer_sip = None
            self.answerer_name = ''
            self.answered = {}
            self.awarded = False
            self._emit_announce()
            self._event('准备下一轮（第 %d 轮）' % self.round)
        return True

    def award(self, correct=True):
        with self.lock:
            if self.state != self.BUZZED or not self.answerer_sip:
                return False
            self.awarded = bool(correct)
            self.state = self.FINISHED
            # 官方在抢答模式下同时回送 RPAR；客户端 mode=0 通常不使用正确性字段
            if self.answerer_id is not None:
                self._send_answer_ret(self.answerer_id, correct)
            self._emit_announce()
            self._event('%s：%s' % ('判定正确' if correct else '判定错误', self.answerer_name or self.answerer_sip))
        return True

    def stop(self, silent=False):
        with self.lock:
            if self.round == 0 and self.state == self.IDLE:
                return
            self.state = self.IDLE
            self.answerer_id = None
            self.answerer_sip = None
            self.answerer_name = ''
            self.awarded = False
            self.answer_start = 0.0
            self._emit_announce()
            if not silent:
                self._event('已结束本轮并通知学生')

    def shutdown(self):
        with self.lock:
            self._stop_flag = True
            if self.state != self.IDLE:
                self.state = self.IDLE
                try:
                    self._emit_announce()
                except Exception:
                    pass
            self.state = self.IDLE

    # ---------- 定时器 ----------
    def _timer_loop(self):
        while not self._stop_flag:
            time.sleep(0.08)
            try:
                with self.lock:
                    if self.state in (self.IDLE, self.READY, self.FINISHED):
                        continue
                    now = time.monotonic()
                    changed = False
                    if self.state == self.THINK and (now - self.think_start) >= self.think_total:
                        self.state = self.ANSWERING
                        if self.mode == 1:
                            self.answer_start = now
                        changed = True
                        self._event('思考时间结束，开始作答/抢答')
                    if (self.state == self.ANSWERING and self.mode == 1
                            and self.answer_total > 0 and self.answer_start
                            and (now - self.answer_start) >= self.answer_total):
                        self.state = self.FINISHED
                        for mid in list(self.member_ids.keys()):
                            self.answered.setdefault(mid, False)
                        changed = True
                        self._event('答题时间到，本轮结束')
                    if (self.state == self.BUZZED and self.answer_total > 0
                            and self.answer_start and not self._timeout_reported
                            and (now - self.answer_start) >= self.answer_total):
                        self._timeout_reported = True
                        self._event('抢答者作答超时')
                    if changed or (now - self._last_emit) >= 0.1:
                        self._emit_announce()
            except Exception as e:
                logger.error('[抢答] 定时器异常：%s', e, exc_info=True)

    # ---------- 收包 ----------
    def handle_packet(self, d, sip, sp=0, via=''):
        if len(d) < 0x1c + 8:
            return False
        try:
            mag = struct.unpack_from('<I', d, 0)[0]
        except struct.error:
            return False
        if mag not in (RESP_ANSWER, RESP_ANSWER_RET):
            return False
        if mag == RESP_ANSWER_RET:
            return True
        body = d[0x1c:]
        if len(body) < 16:
            return True
        member_id = body[0:4]
        answer_len = struct.unpack_from('<I', body, 12)[0]
        answer_raw = body[16:16 + answer_len] if answer_len else b''
        # 去掉可能的结尾 NUL
        while answer_raw.endswith(b'\x00\x00'):
            answer_raw = answer_raw[:-2]
        try:
            answer_text = answer_raw.decode('utf-16-le', errors='replace')
        except Exception:
            answer_text = ''
        with self.lock:
            if self.state not in (self.ANSWERING, self.BUZZED):
                return True
            info = next((i for s, _st, i in self.app.students_snapshot if s == sip), {})
            name = info.get('name') or sip
            if member_id not in self.member_ids:
                # 未选中的学生不参与
                return True
            if self.state == self.BUZZED:
                return True
            if self.mode == 0:
                # 抢答：首个 RPAA 成为抢答者
                self.state = self.BUZZED
                self.answerer_id = member_id
                self.answerer_sip = sip
                self.answerer_name = name
                self.answer_start = time.monotonic()
                self.answered[member_id] = True
                self._timeout_reported = False
                self._send_answer_ret(member_id, False)
                self._emit_announce()
                self._event('抢答成功：%s (%s)' % (name, sip))
            else:
                # 问答：比较答案，记录每个学生是否已答
                if member_id in self.answered:
                    return True
                if not answer_text:
                    correct = False
                elif self.case_sensitive:
                    correct = (answer_text == self.answer_text)
                else:
                    correct = (answer_text.lower() == self.answer_text.lower())
                self.answered[member_id] = True
                self._send_answer_ret(member_id, correct)
                self._event('%s 提交答案“%s” -> %s' % (
                    name, answer_text[:40], '正确' if correct else '错误'))
                if len(self.answered) >= len(self.member_ids):
                    self.state = self.FINISHED
                self._emit_announce()
        return True

    # ---------- 供界面读取 ----------
    def snapshot(self):
        now = time.monotonic()
        with self.lock:
            if self.state == self.THINK:
                remain = max(0.0, self.think_total - (now - self.think_start))
            elif self.state == self.ANSWERING and self.mode == 1 and self.answer_start:
                remain = max(0.0, self.answer_total - (now - self.answer_start))
            elif self.state == self.BUZZED and self.answer_start and self.answer_total:
                remain = max(0.0, self.answer_total - (now - self.answer_start))
            else:
                remain = None
            return {
                'state': self.state, 'round': self.round, 'mode': self.mode,
                'think_total': self.think_total, 'answer_total': self.answer_total,
                'remain': remain, 'answerer': self.answerer_name or self.answerer_sip,
                'answered': len(self.answered), 'members': len(self.member_ids),
                'awarded': self.awarded,
            }


def handle_feature_transaction(d, sip, sp=0, via=''):
    """由主/会话接收线程调用，把事务类数据包交给特性模块处理。"""
    srv = RESPONSE_SERVER
    if srv is not None:
        try:
            if srv.handle_packet(d, sip, sp, via):
                return True
        except Exception as e:
            logger.error('[特性] 处理事务包异常：%s', e, exc_info=True)
    return False


class ResponseWindow(tk.Toplevel):
    """抢答竞赛 / 问答控制窗口。"""

    def __init__(self, app, mode=0):
        super().__init__(app.root)
        self.app = app
        self.closed = False
        self._poll_id = None
        self.seen_events = 0
        self.server = app.response_server
        self.configure(bg='#F0F0F0')
        self.title('抢答竞赛 - ' + APP_TITLE)
        self.protocol('WM_DELETE_WINDOW', self.close)
        try:
            self.transient(app.root)
        except Exception:
            pass
        header = tk.Frame(self, bg=C_WHITE)
        header.pack(fill='x')
        tk.Label(header, text='抢答竞赛', bg=C_WHITE, fg='#2B4C6F',
                 font=FONTS.get('heading')).pack(side='left', padx=16, pady=10)
        tk.Label(header, text='发起抢答或问答，自动判分并公布结果',
                 bg=C_WHITE, fg='#8A8F96', font=FONTS.get('small')).pack(side='left', pady=12)
        tk.Frame(self, bg='#DDDDDD', height=1).pack(fill='x')
        body = tk.Frame(self, bg=C_WHITE, highlightbackground='#D5D9DD',
                        highlightthickness=1)
        body.pack(fill='x', padx=14, pady=(10, 6))
        pad = tk.Frame(body, bg=C_WHITE)
        pad.pack(fill='x', padx=16, pady=12)
        row = tk.Frame(pad, bg=C_WHITE)
        row.pack(fill='x', pady=3)
        tk.Label(row, text='模式：', bg=C_WHITE, font=FONTS.get('body')).pack(side='left')
        self.mode_var = tk.StringVar(value='问答（学生输入答案）' if mode == 1 else '抢答（先抢先得）')
        self.mode_combo = ttk.Combobox(row, textvariable=self.mode_var, state='readonly',
                                       width=20, font=FONTS.get('body'),
                                       values=('抢答（先抢先得）', '问答（学生输入答案）'))
        self.mode_combo.pack(side='left', padx=(4, 14))
        self.mode_combo.current(1 if mode == 1 else 0)
        self.mode_combo.bind('<<ComboboxSelected>>', lambda e: self._mode_changed())
        tk.Label(row, text='思考时间（秒）：', bg=C_WHITE, font=FONTS.get('body')).pack(side='left')
        self.think_var = tk.StringVar(value='10')
        tk.Spinbox(row, from_=0, to=600, textvariable=self.think_var, width=6,
                   font=FONTS.get('body'), relief='flat', bg='#F7F9FB',
                   highlightthickness=1, highlightbackground='#C9D3DD',
                   highlightcolor=C_BLUE).pack(side='left', padx=(4, 0))
        row = tk.Frame(pad, bg=C_WHITE)
        row.pack(fill='x', pady=3)
        tk.Label(row, text='答题时间（秒）：', bg=C_WHITE, font=FONTS.get('body')).pack(side='left')
        self.answer_time_var = tk.StringVar(value='30')
        tk.Spinbox(row, from_=0, to=3600, textvariable=self.answer_time_var, width=6,
                   font=FONTS.get('body'), relief='flat', bg='#F7F9FB',
                   highlightthickness=1, highlightbackground='#C9D3DD',
                   highlightcolor=C_BLUE).pack(side='left', padx=(4, 0))
        self.case_var = tk.BooleanVar(value=False)
        CheckBox(row, app, '区分大小写', variable=self.case_var).pack(side='left', padx=(18, 0))
        row = tk.Frame(pad, bg=C_WHITE)
        row.pack(fill='x', pady=3)
        tk.Label(row, text='参考答案：', bg=C_WHITE, font=FONTS.get('body')).pack(side='left')
        self.answer_var = tk.StringVar()
        self.answer_entry = tk.Entry(row, textvariable=self.answer_var, font=FONTS.get('body'))
        _style_entry(self.answer_entry)
        self.answer_entry.pack(side='left', fill='x', expand=True, padx=(4, 0), ipady=3)
        tk.Label(pad, text='对象：当前选中的学生；未选择时作用于全部已登录学生。抢答模式由学生按抢答键，问答模式由学生输入答案。',
                 bg=C_WHITE, fg='#8A8F96', font=FONTS.get('small'),
                 justify='left', wraplength=590).pack(anchor='w', pady=(4, 8))
        btns = tk.Frame(pad, bg=C_WHITE)
        btns.pack(fill='x')
        self.start_btn = HoverButton(btns, text='开始出题', font=FONTS.get('body'),
                                     bg='#F7FBFF', hover_bg=C_BLUE_LIGHT, fg='#1F5FA8',
                                     padx=16, pady=5, border_color='#7AA7D4',
                                     command=self._start)
        self.start_btn.pack(side='left', padx=(0, 8))
        self.right_btn = HoverButton(btns, text='判定正确', font=FONTS.get('body'),
                                     bg='#F7FBF8', hover_bg='#E2F4E8', fg='#2E7D4F',
                                     padx=14, pady=5, border_color='#9CCFB0',
                                     command=lambda: self._award(True))
        self.right_btn.pack(side='left', padx=(0, 6))
        self.wrong_btn = HoverButton(btns, text='判定错误', font=FONTS.get('body'),
                                     bg='#FFF7F6', hover_bg='#FBE3E1', fg='#B33A34',
                                     padx=14, pady=5, border_color='#E3B0AC',
                                     command=lambda: self._award(False))
        self.wrong_btn.pack(side='left', padx=(0, 6))
        self.stop_btn = HoverButton(btns, text='结束本轮', font=FONTS.get('body'),
                                    bg='#F0F0F0', hover_bg='#E3EEF8', fg='#444444',
                                    padx=14, pady=5, border_color='#C9D3DD',
                                    command=self._stop)
        self.stop_btn.pack(side='left')
        self.status_label = tk.Label(self, text='当前未开始。', bg='#F0F0F0',
                                     fg='#2B4C6F', font=FONTS.get('body_b'),
                                     anchor='w', justify='left')
        self.status_label.pack(fill='x', padx=16, pady=(6, 2))
        log_wrap = tk.Frame(self, bg=C_WHITE, highlightbackground='#D5D9DD',
                            highlightthickness=1)
        log_wrap.pack(fill='both', expand=True, padx=14, pady=(0, 8))
        self.log_text = tk.Text(log_wrap, bd=0, highlightthickness=0, wrap='word',
                                bg=C_WHITE, fg='#333333', font=FONTS.get('text'),
                                padx=10, pady=8, state='disabled', cursor='arrow',
                                selectbackground='#CDE4FA')
        scroll = ttk.Scrollbar(log_wrap, orient='vertical', command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        self.log_text.pack(side='left', fill='both', expand=True)
        bottom = tk.Frame(self, bg='#F0F0F0')
        bottom.pack(fill='x', padx=14, pady=(0, 12))
        HoverButton(bottom, text='关闭', font=FONTS.get('body'), bg='#F0F0F0',
                    hover_bg='#E3EEF8', fg='#444444', padx=18, pady=5,
                    border_color='#AEBBC8', command=self.close).pack(side='right')
        _center_window(self, app.root, 660, 600)
        self.bind('<Escape>', lambda e: self.close())
        self._mode_changed()
        self._poll()

    def _mode_changed(self):
        is_answer = (self.mode_combo.current() == 1)
        try:
            self.answer_entry.configure(state='normal' if is_answer else 'disabled',
                                        disabledbackground='#EEEEEE')
        except Exception:
            pass

    def _start(self):
        try:
            think = int(str(self.think_var.get()).strip() or '0')
            answer = int(str(self.answer_time_var.get()).strip() or '0')
            if not (0 <= think <= 600 and 0 <= answer <= 3600):
                raise ValueError
        except ValueError:
            OfficialDialog.alert(self, '思考时间需为 0~600 秒，答题时间需为 0~3600 秒。', kind='error')
            return
        mode = self.mode_combo.current()
        answer_text = self.answer_var.get().strip()
        if mode == 1 and not answer_text:
            OfficialDialog.alert(self, '问答模式需要填写参考答案。', kind='info')
            return
        if not self.server.start_round(mode, think, answer, answer_text, self.case_var.get()):
            OfficialDialog.alert(self, '没有可参与的学生，请确认学生端在线。', kind='info')
            return
        self.start_btn.configure(text='下一题')

    def _award(self, correct):
        self.server.award(correct)

    def _stop(self):
        self.server.stop()

    def _poll(self):
        if self.closed:
            return
        try:
            st = self.server.snapshot()
            state = st['state']
            mode = st['mode']
            remain = st['remain']
            if state == ResponseServer.IDLE:
                text = '当前未开始。'
            elif state == ResponseServer.READY:
                text = '第 %d 轮准备中...' % st['round']
            elif state == ResponseServer.THINK:
                text = '第 %d 轮 · %s · 思考中，剩余 %.0f 秒' % (
                    st['round'], '问答' if mode == 1 else '抢答', remain or 0)
            elif state == ResponseServer.ANSWERING:
                if mode == 0:
                    text = '第 %d 轮 · 抢答中：等待学生按下抢答键' % st['round']
                else:
                    text = '第 %d 轮 · 作答中：剩余 %.0f 秒，已提交 %d/%d' % (
                        st['round'], remain or 0, st['answered'], st['members'])
            elif state == ResponseServer.BUZZED:
                extra = '，剩余 %.0f 秒' % (remain or 0) if st['answer_total'] else ''
                text = '第 %d 轮 · 抢答成功：%s%s，请判定正确/错误' % (
                    st['round'], st['answerer'] or '', extra)
            else:
                text = '第 %d 轮 · 本轮结束' % st['round']
                if mode == 1:
                    text += '（已提交 %d/%d）' % (st['answered'], st['members'])
                elif st['answerer']:
                    text += '（%s：%s）' % (st['answerer'], '正确' if st['awarded'] else '已公布')
            self.status_label.configure(text=text)
            self.start_btn.configure(text='开始出题' if state == ResponseServer.IDLE else '下一题')
            for btn, enabled in ((self.right_btn, state == ResponseServer.BUZZED),
                                 (self.wrong_btn, state == ResponseServer.BUZZED),
                                 (self.stop_btn, state != ResponseServer.IDLE)):
                btn.set_enabled(enabled)
            while self.seen_events < len(self.server.events):
                line = self.server.events[self.seen_events]
                self.seen_events += 1
                self.log_text.configure(state='normal')
                self.log_text.insert('end', line + '\n')
                self.log_text.configure(state='disabled')
                self.log_text.see('end')
        except Exception:
            logger.error('[抢答窗口] 刷新状态失败：%s', _traceback.format_exc())
        try:
            self._poll_id = self.after(150, self._poll)
        except Exception:
            pass

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            if self._poll_id is not None:
                self.after_cancel(self._poll_id)
        except Exception:
            pass
        try:
            self.server.stop()
        except Exception:
            pass
        try:
            self.destroy()
        except Exception:
            pass
        if getattr(self.app, 'response_window', None) is self:
            self.app.response_window = None


# -------------------- 特性接入的界面方法 --------------------
def _gui_open_response_window(self, mode=0):
    if not self.require_students('抢答竞赛'):
        return
    global RESPONSE_SERVER
    if self.response_server is None:
        self.response_server = ResponseServer(self)
        RESPONSE_SERVER = self.response_server
    if self.response_window is not None:
        try:
            if mode >= 0:
                self.response_window.mode_combo.current(1 if mode == 1 else 0)
                self.response_window._mode_changed()
            self.response_window.lift()
            self.response_window.focus_set()
            return
        except Exception:
            self.response_window = None
    self.response_window = ResponseWindow(self, mode=mode)


def _gui_shutdown_response(self):
    global RESPONSE_SERVER
    srv = getattr(self, 'response_server', None)
    if srv is not None:
        try:
            srv.shutdown()
        except Exception:
            pass
    RESPONSE_SERVER = None


TeacherGui.open_response_window = _gui_open_response_window
TeacherGui._shutdown_response = _gui_shutdown_response


# -------------------- 本地网页考试（非官方考试协议） --------------------
# 学生通过浏览器访问教师机上的临时 HTTP 服务答题；不依赖极域学生端协议。
import http.server
import html
import csv
import copy
import secrets
import urllib.parse


def _exam_default_dir():
    candidates = [
        os.path.join(APP_DIR, 'exams'),
        os.path.join(os.path.expanduser('~'), '.jiyu_teacher_exams'),
    ]
    for base in candidates:
        try:
            os.makedirs(os.path.join(base, 'results'), exist_ok=True)
            os.makedirs(os.path.join(base, 'exports'), exist_ok=True)
            probe = os.path.join(base, 'results', '.write_test')
            with open(probe, 'w', encoding='utf-8') as fh:
                fh.write('ok')
            os.remove(probe)
            return base
        except OSError:
            continue
    return os.path.join(os.path.expanduser('~'), '.jiyu_teacher_exams')


EXAM_DATA_DIR = _exam_default_dir()
EXAM_HTTP_PORT = 8765
EXAM_TYPE_LABELS = {
    'single': '单选题',
    'multiple': '多选题',
    'truefalse': '判断题',
    'fill': '填空题',
    'essay': '问答题',
}
EXAM_TYPE_VALUES = ('单选题', '多选题', '判断题', '填空题', '问答题')
EXAM_LABEL_TYPES = {v: k for k, v in EXAM_TYPE_LABELS.items()}


def _exam_now():
    return datetime.datetime.now().isoformat(timespec='seconds')


def _exam_time_text(value):
    if not value:
        return '—'
    try:
        if value.endswith('Z'):
            dt = datetime.datetime.fromisoformat(value[:-1] + '+00:00').astimezone()
        else:
            dt = datetime.datetime.fromisoformat(value)
        return dt.strftime('%m-%d %H:%M:%S')
    except Exception:
        return str(value)[:19]


def _exam_atomic_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _exam_default_question():
    return {
        'id': uuid.uuid4().hex,
        'type': 'single',
        'title': '',
        'options': ['选项 A', '选项 B', '选项 C', '选项 D'],
        'answer': '',
        'score': 5,
    }


def _exam_normalize_answer(raw):
    if isinstance(raw, (list, tuple)):
        text = ''.join(str(x) for x in raw)
    else:
        text = str(raw if raw is not None else '')
    return ''.join(ch for ch in text.upper() if 'A' <= ch <= 'Z')


class ExamStore:
    def __init__(self, data_dir=None):
        self.data_dir = data_dir or EXAM_DATA_DIR
        self.results_dir = os.path.join(self.data_dir, 'results')
        self.exports_dir = os.path.join(self.data_dir, 'exports')
        os.makedirs(self.results_dir, exist_ok=True)
        os.makedirs(self.exports_dir, exist_ok=True)

    def list_exams(self):
        exams = []
        try:
            names = os.listdir(self.data_dir)
        except OSError:
            return []
        for name in names:
            if not name.endswith('.json') or name.startswith('.'):
                continue
            try:
                with open(os.path.join(self.data_dir, name), 'r', encoding='utf-8') as fh:
                    exam = json.load(fh)
                if isinstance(exam, dict) and isinstance(exam.get('questions'), list):
                    exams.append(exam)
            except Exception:
                continue
        exams.sort(key=lambda e: e.get('modified_at') or e.get('created_at') or '', reverse=True)
        return exams

    def save_exam(self, exam):
        exam = dict(exam)
        if not exam.get('id'):
            exam['id'] = uuid.uuid4().hex
        now = _exam_now()
        exam.setdefault('created_at', now)
        exam['modified_at'] = now
        exam['questions'] = [dict(q) for q in exam.get('questions', [])]
        for q in exam['questions']:
            if not q.get('id'):
                q['id'] = uuid.uuid4().hex
        _exam_atomic_json(os.path.join(self.data_dir, exam['id'] + '.json'), exam)
        return exam

    def save_result(self, result):
        path = result.get('result_path')
        if not path:
            stamp = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
            path = os.path.join(self.results_dir, '%s_%s.json' % (result.get('exam', {}).get('id', 'exam'), stamp))
        _exam_atomic_json(path, result)
        return path


EXAM_STORE = ExamStore()


# -------------------- 考试会话与 HTTP 服务 --------------------
class _ExamHTTPServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, handler, exam_server):
        self.exam_server = exam_server
        super().__init__(address, handler)


class ExamServer:
    """一次网页考试会话。所有 HTTP 线程通过 self.lock 访问提交数据。"""

    def __init__(self, exam, store=None, host='0.0.0.0', base_port=EXAM_HTTP_PORT, url_host=None):
        self.exam = copy.deepcopy(exam)
        self.store = store or EXAM_STORE
        self.host = host
        self.base_port = int(base_port)
        self.url_host = url_host or ip
        self.lock = threading.RLock()
        self.submissions = {}
        self.by_key = {}
        self.active = True
        self.started_at = time.time()
        minutes = float(exam.get('duration') or 0)
        self.duration = max(1.0, minutes) * 60.0
        self.deadline = self.started_at + self.duration
        self.stopped_at = None
        self.httpd = None
        self.thread = None
        self.port = None
        self.url = None
        self.result_path = None
        self._result_saved_once = False
        self._saved_text = None

    # ---------- 生命周期 ----------
    def start_http(self):
        last_error = None
        for port in range(self.base_port, self.base_port + 30):
            try:
                httpd = _ExamHTTPServer((self.host, port), _ExamRequestHandler, self)
            except OSError as e:
                last_error = e
                continue
            self.httpd = httpd
            self.port = port
            self.thread = threading.Thread(target=httpd.serve_forever, name='exam-http', daemon=True)
            self.thread.start()
            self.url = 'http://%s:%d/' % (self.url_host, port)
            return self.url
        raise RuntimeError('无法启动考试网页服务器：%s' % last_error)

    def stop(self):
        with self.lock:
            if not self.active and self.httpd is None:
                return
            self.active = False
            self.stopped_at = _exam_now()
            try:
                self._save_result_locked()
            except Exception:
                logger.exception('[考试] 保存考试结果失败')
            httpd = self.httpd
            self.httpd = None
        if httpd is not None:
            try:
                httpd.shutdown()
            except Exception:
                pass
            try:
                httpd.server_close()
            except Exception:
                pass
            if self.thread is not None:
                try:
                    self.thread.join(timeout=2)
                except Exception:
                    pass

    def is_open(self):
        with self.lock:
            if not self.active:
                return False
            # 给浏览器自动提交和网络传输留一点余量。
            return time.time() <= self.deadline + 35

    def remaining(self):
        return max(0.0, self.deadline - time.time())

    # ---------- 提交数据 ----------
    def create_submission(self, name, student_no=''):
        name = str(name or '').strip()[:60]
        student_no = str(student_no or '').strip()[:40]
        if not name:
            raise ValueError('请输入姓名')
        key = name + '|' + student_no
        with self.lock:
            sid = self.by_key.get(key)
            if sid and sid in self.submissions:
                return sid
            sid = secrets.token_urlsafe(18)
            n = len(self.exam.get('questions', []))
            self.submissions[sid] = {
                'sid': sid,
                'name': name,
                'student_no': student_no,
                'answers': {},
                'scores': [None] * n,
                'graded': [False] * n,
                'started_at': _exam_now(),
                'updated_at': _exam_now(),
                'submitted': False,
                'submitted_at': None,
            }
            self.by_key[key] = sid
            return sid

    def submit(self, sid, raw_answers):
        with self.lock:
            if not self.is_open():
                return False, '考试已结束，无法提交。'
            sub = self.submissions.get(sid)
            if sub is None:
                return False, '找不到作答记录，请重新进入考试。'
            if sub.get('submitted'):
                return False, '这份答卷已经提交过了。'
            questions = self.exam.get('questions', [])
            answers = {}
            for i, q in enumerate(questions):
                raw = raw_answers.get(str(i))
                typ = q.get('type')
                if typ == 'multiple':
                    if raw is None:
                        raw = []
                    if not isinstance(raw, (list, tuple)):
                        raw = [raw]
                    answers[str(i)] = _exam_normalize_answer(raw)
                elif typ in ('single', 'truefalse'):
                    answers[str(i)] = _exam_normalize_answer(raw)
                else:
                    text = str(raw if raw is not None else '')
                    answers[str(i)] = text[:20000]
            sub['answers'] = answers
            self._grade_locked(sub)
            sub['submitted'] = True
            sub['submitted_at'] = _exam_now()
            sub['updated_at'] = sub['submitted_at']
            self._save_result_locked()
            return True, ''

    def _grade_locked(self, sub):
        questions = self.exam.get('questions', [])
        n = len(questions)
        scores = list(sub.get('scores') or [None] * n)
        graded = list(sub.get('graded') or [False] * n)
        if len(scores) < n:
            scores += [None] * (n - len(scores))
        if len(graded) < n:
            graded += [False] * (n - len(graded))
        for i, q in enumerate(questions):
            typ = q.get('type')
            full = float(q.get('score') or 0)
            ans = str(sub.get('answers', {}).get(str(i), '') or '')
            if typ in ('single', 'truefalse'):
                scores[i] = full if _exam_normalize_answer(ans) == _exam_normalize_answer(q.get('answer', '')) else 0.0
                graded[i] = True
            elif typ == 'multiple':
                scores[i] = full if _exam_normalize_answer(ans) == _exam_normalize_answer(q.get('answer', '')) else 0.0
                graded[i] = True
            elif typ == 'fill':
                accepted = [x.strip().casefold() for x in str(q.get('answer') or '').split('|') if x.strip()]
                scores[i] = full if accepted and ans.strip().casefold() in accepted else 0.0
                graded[i] = True
            else:
                scores[i] = None
                graded[i] = False
        sub['scores'] = scores
        sub['graded'] = graded

    def set_scores(self, sid, scores):
        with self.lock:
            sub = self.submissions.get(sid)
            if sub is None:
                return False, '找不到该学生提交。'
            questions = self.exam.get('questions', [])
            if len(scores) != len(questions):
                return False, '评分数量与题目数量不一致。'
            clean = []
            for i, (q, value) in enumerate(zip(questions, scores)):
                try:
                    val = float(value)
                except (TypeError, ValueError):
                    return False, '第 %d 题分数不是有效数字。' % (i + 1)
                maximum = float(q.get('score') or 0)
                if val < 0 or val > maximum + 1e-6:
                    return False, '第 %d 题分数应在 0 到 %g 之间。' % (i + 1, maximum)
                clean.append(val)
            sub['scores'] = clean
            sub['graded'] = [True] * len(questions)
            sub['updated_at'] = _exam_now()
            self._save_result_locked()
            return True, ''

    @staticmethod
    def total_score(sub):
        return sum(float(x or 0) for x in (sub.get('scores') or []))

    @staticmethod
    def pending_grade(sub, n_questions):
        if not sub.get('submitted'):
            return False
        graded = list(sub.get('graded') or [])
        return any(not (graded[i] if i < len(graded) else False) for i in range(n_questions))

    def _save_result_locked(self):
        payload = {
            'exam': copy.deepcopy(self.exam),
            'started_at': datetime.datetime.fromtimestamp(self.started_at).isoformat(timespec='seconds'),
            'deadline': datetime.datetime.fromtimestamp(self.deadline).isoformat(timespec='seconds'),
            'stopped_at': self.stopped_at,
            'saved_at': _exam_now(),
            'submissions': copy.deepcopy(list(self.submissions.values())),
        }
        if not self.result_path:
            stamp = datetime.datetime.fromtimestamp(self.started_at).strftime('%Y%m%d_%H%M%S')
            self.result_path = os.path.join(self.store.results_dir, '%s_%s.json' %
                                            (self.exam.get('id', 'exam'), stamp))
        payload['result_path'] = self.result_path
        self.store.save_result(payload)

    def snapshot(self):
        with self.lock:
            return {
                'exam': copy.deepcopy(self.exam),
                'active': bool(self.active),
                'started_at': self.started_at,
                'deadline': self.deadline,
                'stopped_at': self.stopped_at,
                'port': self.port,
                'url': self.url,
                'remaining': self.remaining() if self.active else 0.0,
                'submissions': [copy.deepcopy(s) for s in self.submissions.values()],
            }


# -------------------- 学生端网页 --------------------
_EXAM_STYLE = '''
*{box-sizing:border-box}body{margin:0;background:#eef3f8;color:#1d2d42;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;line-height:1.65}
.wrap{max-width:880px;margin:0 auto;padding:26px 16px 48px}
.card{background:#fff;border:1px solid #dce6f1;border-radius:16px;box-shadow:0 8px 28px rgba(25,60,100,.08);padding:24px}
h1{font-size:24px;margin:0 0 4px}h2{font-size:17px;margin:0 0 10px}.sub{color:#66788d;font-size:13px;margin:0 0 18px}
.row{display:flex;gap:12px;flex-wrap:wrap}.row>*{flex:1;min-width:180px}
label{font-size:13px;color:#52667c;display:block;margin-bottom:5px}input[type=text],textarea{width:100%;font:inherit;border:1px solid #c9d8e9;border-radius:9px;padding:9px 10px;background:#fbfdff}
input[type=text]:focus,textarea:focus{outline:3px solid rgba(31,111,235,.15);border-color:#73a5ee}textarea{min-height:88px;resize:vertical}
.btn{display:inline-flex;align-items:center;justify-content:center;border:0;border-radius:10px;padding:10px 20px;font:inherit;font-weight:700;cursor:pointer;background:linear-gradient(135deg,#2e9bf0,#1f6feb);color:#fff;box-shadow:0 5px 14px rgba(31,111,235,.2)}
.btn:hover{filter:brightness(.97)}.topline{display:flex;justify-content:space-between;gap:16px;flex-wrap:wrap;align-items:flex-start;margin-bottom:14px}
.meta{font-size:13px;color:#66788d}.timer{font-size:15px;font-weight:700;color:#1f6feb;background:#eef5ff;border:1px solid #d5e4f8;border-radius:10px;padding:7px 12px;white-space:nowrap}
.q{border-top:1px solid #edf2f8;padding:20px 0}.q:first-of-type{border-top:0}.qtitle{white-space:pre-wrap;word-break:break-word;font-size:15.5px;margin:0 0 12px}
.qno{color:#1f6feb;font-weight:700}.points{color:#66788d;font-size:12.5px;font-weight:400;margin-left:6px}
.opt{display:block;border:1px solid #d9e4f1;border-radius:10px;padding:9px 12px;margin:7px 0;cursor:pointer;background:#fbfdff}.opt:hover{border-color:#9fc2f0;background:#f5faff}
.opt input{margin-right:8px;vertical-align:-1px}.opt span.letter{font-weight:700;color:#355b85;margin-right:7px}
.essay{min-height:110px}.actions{display:flex;justify-content:flex-end;gap:10px;margin-top:18px;flex-wrap:wrap}
.notice{background:#fff;border:1px solid #dce6f1;border-radius:16px;padding:32px;text-align:center}.notice h1{font-size:26px}.notice p{color:#66788d}
.badge{display:inline-block;background:#e9f7ef;color:#16875d;border-radius:999px;padding:3px 10px;font-size:12px;font-weight:700}
.footer{text-align:center;color:#8a99aa;font-size:12px;margin-top:18px}
@media(max-width:600px){.wrap{padding:14px 10px 30px}.card{padding:16px}h1{font-size:21px}}
'''


def _exam_html_page(title, body):
    return ('<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            '<title>%s</title><style>%s</style></head><body><div class="wrap">%s'
            '<div class="footer">极域教师端模拟器 · 本地网页考试</div></div></body></html>'
            % (html.escape(title), _EXAM_STYLE, body))


def _exam_identity_html(exam):
    body = (
        '<div class="card"><h1>%s</h1><p class="sub">%s · 请先填写姓名后开始答题</p>'
        '<form method="post" action="/start"><div class="row">'
        '<div><label for="name">姓名（必填）</label><input id="name" name="name" type="text" maxlength="60" required autofocus></div>'
        '<div><label for="student_no">学号（可选）</label><input id="student_no" name="student_no" type="text" maxlength="40"></div>'
        '</div><div class="actions"><button class="btn" type="submit">开始答题</button></div></form>'
        '<p class="sub" style="margin-top:16px;">提交后请等待教师评分；考试期间请勿关闭此页面。</p></div>'
        % (html.escape(str(exam.get('title', '考试'))), html.escape('%d 分钟 · %d 题' %
           (int(exam.get('duration') or 0), len(exam.get('questions', [])))))
    )
    return _exam_html_page('进入考试', body)


def _exam_question_html(q, index, sub):
    qtype = q.get('type')
    raw = str(sub.get('answers', {}).get(str(index), '') or '')
    title = html.escape(str(q.get('title', '')))
    points = html.escape(str(q.get('score', 0)))
    head = ('<div class="q"><p class="qtitle"><span class="qno">%d.</span> %s'
            '<span class="points">（%s 分 · %s）</span></p>'
            % (index + 1, title, points, html.escape(EXAM_TYPE_LABELS.get(qtype, qtype))))
    if qtype in ('single', 'multiple', 'truefalse'):
        options = ['正确', '错误'] if qtype == 'truefalse' else (q.get('options') or [])
        selected = _exam_normalize_answer(raw)
        multiple = qtype == 'multiple'
        parts = []
        for j, text in enumerate(options):
            letter = chr(65 + j)
            checked = ' checked' if ((letter in selected and multiple) or (selected == letter and not multiple)) else ''
            input_type = 'checkbox' if multiple else 'radio'
            parts.append('<label class="opt"><input type="%s" name="q_%d" value="%s"%s>'
                         '<span class="letter">%s.</span>%s</label>'
                         % (input_type, index, html.escape(letter), checked,
                            html.escape(letter), html.escape(str(text))))
        return head + ''.join(parts) + '</div>'
    if qtype == 'fill':
        return head + ('<input type="text" name="q_%d" value="%s" maxlength="500">'
                       % (index, html.escape(raw, quote=True))) + '</div>'
    return head + ('<textarea class="essay" name="q_%d" maxlength="20000">%s</textarea>'
                   % (index, html.escape(raw))) + '</div>'


def _exam_paper_html(exam, sub, remaining):
    questions = exam.get('questions', [])
    qhtml = ''.join(_exam_question_html(q, i, sub) for i, q in enumerate(questions))
    body = (
        '<div class="card"><div class="topline"><div><h1>%s</h1>'
        '<div class="meta">%s · %s（%s）</div></div>'
        '<div class="timer">剩余时间：<span id="timer">--:--</span></div></div>'
        '<form id="examForm" method="post" action="/submit">%s'
        '<div class="actions"><button class="btn" type="submit" id="submitBtn">提交试卷</button></div>'
        '</form></div>'
        '<script>(function(){var remain=%d;var el=document.getElementById("timer");'
        'var form=document.getElementById("examForm");var sent=false;'
        'function show(){var s=Math.max(0,Math.floor(remain));var m=Math.floor(s/60);'
        'el.textContent=(m<10?"0":"")+m+":"+(s%%60<10?"0":"")+(s%%60);}'
        'function tick(){show();if(remain<=0){if(!sent){sent=true;form.submit();}return;}'
        'remain-=1;setTimeout(tick,1000);}tick();'
        'window.addEventListener("beforeunload",function(e){if(!sent){e.preventDefault();e.returnValue="";}});'
        '})();</script>'
        % (html.escape(str(exam.get('title', '考试'))),
           html.escape('%d 分钟' % int(exam.get('duration') or 0)),
           html.escape(str(sub.get('name', ''))),
           html.escape(str(sub.get('student_no', '')) or '未填学号'),
           qhtml, max(0, int(remaining)))
    )
    return _exam_html_page(str(exam.get('title', '考试')), body)


def _exam_submitted_html(exam, sub):
    body = (
        '<div class="notice"><h1>✓ 试卷已提交</h1>'
        '<p>%s · 提交时间：%s</p>'
        '<p>客观题已自动评分，问答题等待教师评分。</p>'
        '<p><span class="badge">已提交</span></p></div>'
        % (html.escape(str(exam.get('title', '考试'))), html.escape(_exam_time_text(sub.get('submitted_at'))))
    )
    return _exam_html_page('试卷已提交', body)


def _exam_closed_html():
    body = ('<div class="notice"><h1>考试未开放</h1><p>这场考试尚未开始，或者已经结束。</p></div>')
    return _exam_html_page('考试未开放', body)


class _ExamRequestHandler(http.server.BaseHTTPRequestHandler):
    server_version = 'JiYuLocalExam/1.0'

    def log_message(self, fmt, *args):
        try:
            logger.debug('[考试网页] ' + fmt, *args)
        except Exception:
            pass

    def _srv(self):
        return self.server.exam_server

    def _cookie_sid(self):
        raw = self.headers.get('Cookie', '')
        m = re.search(r'(?:^|;\s*)jy_exam_sid=([A-Za-z0-9_\-]+)', raw)
        return m.group(1) if m else None

    def _send(self, code, text, content_type='text/html; charset=utf-8', extra_headers=None):
        data = text.encode('utf-8') if isinstance(text, str) else text
        self.send_response(code)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        for key, value in (extra_headers or []):
            self.send_header(key, value)
        self.end_headers()
        try:
            self.wfile.write(data)
        except Exception:
            pass

    def _redirect(self, location, cookie=None):
        self.send_response(303)
        self.send_header('Location', location)
        if cookie:
            self.send_header('Set-Cookie', cookie + '; Path=/; HttpOnly; SameSite=Lax')
        self.send_header('Content-Length', '0')
        self.end_headers()

    def _read_form(self):
        try:
            length = int(self.headers.get('Content-Length', '0') or '0')
        except ValueError:
            length = 0
        if length < 0 or length > 1024 * 1024:
            return None
        return urllib.parse.parse_qs(self.rfile.read(length).decode('utf-8', 'replace'),
                                     keep_blank_values=True)

    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        if path == '/favicon.ico':
            self._send(204, b'', 'image/x-icon')
            return
        if path not in ('/', '/index.html'):
            self._send(404, 'Not Found', 'text/plain; charset=utf-8')
            return
        srv = self._srv()
        sid = self._cookie_sid()
        with srv.lock:
            sub = srv.submissions.get(sid) if sid else None
            if sub is not None and sub.get('submitted'):
                page = _exam_submitted_html(srv.exam, sub)
            elif srv.is_open():
                if sub is not None:
                    page = _exam_paper_html(srv.exam, sub, srv.remaining())
                else:
                    page = _exam_identity_html(srv.exam)
            else:
                page = _exam_closed_html()
        self._send(200, page)

    def do_POST(self):
        path = urllib.parse.urlsplit(self.path).path
        form = self._read_form()
        if form is None:
            self._send(413, 'Request too large', 'text/plain; charset=utf-8')
            return
        srv = self._srv()
        if path == '/start':
            if not srv.is_open():
                self._send(200, _exam_closed_html())
                return
            name = (form.get('name') or [''])[0]
            student_no = (form.get('student_no') or [''])[0]
            try:
                sid = srv.create_submission(name, student_no)
            except ValueError as e:
                self._send(400, '<h1>%s</h1>' % html.escape(str(e)))
                return
            self._redirect('/', 'jy_exam_sid=' + sid)
            return
        if path == '/submit':
            sid = self._cookie_sid()
            if not sid:
                self._redirect('/')
                return
            with srv.lock:
                sub = srv.submissions.get(sid)
                if sub is None:
                    self._redirect('/')
                    return
                if sub.get('submitted'):
                    page = _exam_submitted_html(srv.exam, sub)
                    self._send(200, page)
                    return
                if not srv.is_open():
                    self._send(200, _exam_closed_html())
                    return
                questions = srv.exam.get('questions', [])
                answers = {}
                for i, q in enumerate(questions):
                    key = 'q_%d' % i
                    vals = form.get(key, [])
                    if q.get('type') == 'multiple':
                        answers[str(i)] = vals
                    else:
                        answers[str(i)] = vals[0] if vals else ''
                ok, message = srv.submit(sid, answers)
            if not ok:
                self._send(200, _exam_html_page('提交失败', '<div class="notice"><h1>提交失败</h1><p>%s</p></div>' % html.escape(message)))
                return
            self._redirect('/')
            return
        self._send(404, 'Not Found', 'text/plain; charset=utf-8')


def _exam_ishint(qtype):
    return {
        'single': '答案填一个选项字母，例如 A',
        'multiple': '答案填多个选项字母，例如 ABD',
        'truefalse': '选项固定为“正确/错误”；答案填 A（正确）或 B（错误）',
        'fill': '答案可用 | 分隔多个可接受写法，例如 北京|北京市',
        'essay': '填写参考答案，供教师评分时参考；问答题不自动判分',
    }.get(qtype, '')


def _exam_student_answer_text(q, raw):
    qtype = q.get('type')
    if not raw:
        return '（未作答）'
    if qtype == 'truefalse':
        options = ['正确', '错误']
        letters = _exam_normalize_answer(raw)
        return '；'.join('%s. %s' % (ch, options[ord(ch) - 65]) for ch in letters if 'A' <= ch <= 'B') or '（未作答）'
    if qtype in ('single', 'multiple'):
        options = q.get('options') or []
        letters = _exam_normalize_answer(raw)
        parts = []
        for ch in letters:
            idx = ord(ch) - 65
            if 0 <= idx < len(options):
                parts.append('%s. %s' % (ch, options[idx]))
            else:
                parts.append(ch)
        return '；'.join(parts) or '（未作答）'
    return str(raw)


class ExamEditorWindow(tk.Toplevel):
    """本地试卷编辑器（不是极域官方 .qiz 编辑器）。"""

    def __init__(self, app, exam=None, on_saved=None):
        super().__init__(app.root)
        self.app = app
        self.on_saved = on_saved
        self.closed = False
        self.loading = False
        self.current = -1
        self.exam_id = (exam or {}).get('id')
        self.created_at = (exam or {}).get('created_at') or _exam_now()
        questions = copy.deepcopy((exam or {}).get('questions') or [])
        if not questions:
            questions = [_exam_default_question()]
        for q in questions:
            q.setdefault('id', uuid.uuid4().hex)
            q.setdefault('type', 'single')
            q.setdefault('title', '')
            q.setdefault('options', [])
            q.setdefault('answer', '')
            q.setdefault('score', 5)
        self.questions = questions
        self._initial_title = str((exam or {}).get('title') or '')
        self._initial_duration = str((exam or {}).get('duration') or 30)
        self.configure(bg='#F0F0F0')
        self.title(('编辑试卷' if exam and exam.get('id') else '创建试卷') + ' - ' + APP_TITLE)
        self.protocol('WM_DELETE_WINDOW', self.close)
        self._build_ui()
        self._refresh_list(0)
        _center_window(self, app.root, 1020, 730)
        self.bind('<Escape>', lambda e: self.close())

    def _text(self, parent, height=4, **kwargs):
        txt = tk.Text(parent, height=height, wrap='word', bd=0, bg='#F7F9FB',
                      fg='#26384C', font=FONTS.get('text'), padx=9, pady=7,
                      highlightthickness=1, highlightbackground='#C9D3DD',
                      highlightcolor=C_BLUE, relief='flat', undo=True,
                      insertbackground='#333333', **kwargs)
        return txt

    def _build_ui(self):
        header = tk.Frame(self, bg=C_WHITE)
        header.pack(fill='x')
        tk.Label(header, text=('编辑试卷' if self.exam_id else '创建试卷'), bg=C_WHITE, fg='#2B4C6F',
                 font=FONTS.get('heading')).pack(side='left', padx=16, pady=10)
        tk.Label(header, text='本地网页考试试卷（不兼容极域官方 .qiz 格式）',
                 bg=C_WHITE, fg='#8A8F96', font=FONTS.get('small')).pack(side='left', pady=12)
        tk.Frame(self, bg='#DDDDDD', height=1).pack(fill='x')

        top = tk.Frame(self, bg='#F0F0F0')
        top.pack(fill='x', padx=14, pady=(12, 6))
        tk.Label(top, text='试卷名称：', bg='#F0F0F0', font=FONTS.get('body')).pack(side='left')
        self.title_var = tk.StringVar(value=self._initial_title)
        name_entry = tk.Entry(top, textvariable=self.title_var, font=FONTS.get('text'), width=35)
        _style_entry(name_entry)
        name_entry.pack(side='left', padx=(4, 20), ipady=4)
        tk.Label(top, text='考试时间（分钟）：', bg='#F0F0F0', font=FONTS.get('body')).pack(side='left')
        self.duration_var = tk.StringVar(value=self._initial_duration)
        dur_entry = tk.Entry(top, textvariable=self.duration_var, font=FONTS.get('text'), width=6)
        _style_entry(dur_entry)
        dur_entry.pack(side='left', padx=(4, 20), ipady=4)
        self.total_label = tk.Label(top, text='', bg='#F0F0F0', fg='#66788D', font=FONTS.get('small'))
        self.total_label.pack(side='left')

        body = tk.Frame(self, bg='#F0F0F0')
        body.pack(fill='both', expand=True, padx=14, pady=(0, 10))
        left = tk.Frame(body, bg=C_WHITE, width=260, highlightbackground='#D5D9DD', highlightthickness=1)
        left.pack(side='left', fill='y', padx=(0, 12))
        left.pack_propagate(False)
        tk.Label(left, text='题目列表', bg=C_WHITE, fg='#2B4C6F', font=FONTS.get('body_b'),
                 anchor='w').pack(fill='x', padx=12, pady=(10, 6))
        self.qlist = tk.Listbox(left, bd=0, highlightthickness=0, activestyle='none',
                                font=FONTS.get('small'), bg='#FBFDFF', fg='#26384C',
                                selectbackground='#CFE4F7', selectforeground='#1F3B57',
                                exportselection=False)
        self.qlist.pack(fill='both', expand=True, padx=8, pady=(0, 6))
        self.qlist.bind('<<ListboxSelect>>', self._on_select)
        qbtns = tk.Frame(left, bg=C_WHITE)
        qbtns.pack(fill='x', padx=8, pady=(0, 10))
        for text, command in (('添加', self._add_question), ('删除', self._delete_question),
                              ('上移', lambda: self._move_question(-1)), ('下移', lambda: self._move_question(1))):
            HoverButton(qbtns, text=text, command=command, font=FONTS.get('small'), bg='#F0F0F0',
                        hover_bg='#E3EEF8', fg='#444444', padx=8, pady=3,
                        border_color='#C9D3DD').pack(side='left', padx=(0, 4))

        right = tk.Frame(body, bg=C_WHITE, highlightbackground='#D5D9DD', highlightthickness=1)
        right.pack(side='left', fill='both', expand=True)
        form = tk.Frame(right, bg=C_WHITE)
        form.pack(fill='both', expand=True, padx=16, pady=12)
        row = tk.Frame(form, bg=C_WHITE)
        row.pack(fill='x', pady=(0, 8))
        tk.Label(row, text='题型：', bg=C_WHITE, font=FONTS.get('body')).pack(side='left')
        self.type_var = tk.StringVar(value='单选题')
        self.type_combo = ttk.Combobox(row, textvariable=self.type_var, state='readonly',
                                       values=EXAM_TYPE_VALUES, width=12, font=FONTS.get('body'))
        self.type_combo.pack(side='left', padx=(4, 20))
        self.type_combo.bind('<<ComboboxSelected>>', lambda e: self._on_type_changed())
        tk.Label(row, text='分值：', bg=C_WHITE, font=FONTS.get('body')).pack(side='left')
        self.score_var = tk.StringVar(value='5')
        self.score_entry = tk.Entry(row, textvariable=self.score_var, font=FONTS.get('text'), width=8)
        _style_entry(self.score_entry)
        self.score_entry.pack(side='left', padx=(4, 0), ipady=3)

        tk.Label(form, text='题干', bg=C_WHITE, fg='#66788D', font=FONTS.get('small'),
                 anchor='w').pack(fill='x', pady=(4, 3))
        self.qtext = self._text(form, height=5)
        self.qtext.pack(fill='x', pady=(0, 9))
        tk.Label(form, text='选项（每行一个，仅单选题/多选题使用）', bg=C_WHITE, fg='#66788D',
                 font=FONTS.get('small'), anchor='w').pack(fill='x', pady=(0, 3))
        self.otext = self._text(form, height=6)
        self.otext.pack(fill='x', pady=(0, 9))
        tk.Label(form, text='参考答案', bg=C_WHITE, fg='#66788D', font=FONTS.get('small'),
                 anchor='w').pack(fill='x', pady=(0, 3))
        self.answer_var = tk.StringVar()
        self.answer_entry = tk.Entry(form, textvariable=self.answer_var, font=FONTS.get('text'))
        _style_entry(self.answer_entry)
        self.answer_entry.pack(fill='x', ipady=4)
        self.hint_label = tk.Label(form, text='', bg=C_WHITE, fg='#8A8F96', font=FONTS.get('small'),
                                   anchor='w', justify='left', wraplength=600)
        self.hint_label.pack(fill='x', pady=(6, 0))

        bottom = tk.Frame(self, bg='#F0F0F0')
        bottom.pack(fill='x', padx=14, pady=(0, 12))
        HoverButton(bottom, text='保存试卷', font=FONTS.get('body'), bg='#F7FBFF',
                    hover_bg=C_BLUE_LIGHT, fg='#1F5FA8', padx=18, pady=5,
                    border_color='#7AA7D4', command=self._save_exam).pack(side='right')
        HoverButton(bottom, text='取消', font=FONTS.get('body'), bg='#F0F0F0',
                    hover_bg='#E3EEF8', fg='#444444', padx=18, pady=5,
                    border_color='#C9D3DD', command=self.close).pack(side='right', padx=(0, 8))

    def _exam_title(self):
        return ''

    def _exam_duration(self):
        return '30'

    def _set_text(self, widget, value):
        widget.delete('1.0', 'end')
        widget.insert('1.0', value)

    def _get_text(self, widget):
        return widget.get('1.0', 'end').strip()

    def _on_type_changed(self):
        if self.loading:
            return
        label = self.type_var.get()
        qtype = EXAM_LABEL_TYPES.get(label, 'single')
        self.hint_label.configure(text=_exam_ishint(qtype))
        if qtype == 'truefalse':
            self._set_text(self.otext, '正确\n错误')
        elif qtype in ('single', 'multiple'):
            if self._get_text(self.otext) in ('正确\n错误', '正确\r\n错误', ''):
                self._set_text(self.otext, '选项 A\n选项 B\n选项 C\n选项 D')

    def _on_select(self, _event=None):
        sel = self.qlist.curselection()
        if not sel:
            return
        idx = sel[0]
        if idx == self.current:
            return
        self._commit_current()
        self.current = idx
        self._load_question(idx)

    def _commit_current(self):
        if self.current < 0 or self.current >= len(self.questions):
            return
        q = self.questions[self.current]
        qtype = EXAM_LABEL_TYPES.get(self.type_var.get(), 'single')
        q['type'] = qtype
        q['title'] = self._get_text(self.qtext)
        if qtype == 'truefalse':
            q['options'] = ['正确', '错误']
        elif qtype in ('single', 'multiple'):
            q['options'] = [x.strip() for x in self._get_text(self.otext).splitlines() if x.strip()]
        else:
            q['options'] = []
        ans = self.answer_var.get().strip()
        if qtype in ('single', 'multiple'):
            ans = _exam_normalize_answer(ans)
        elif qtype == 'truefalse':
            a = ans.strip()
            if a in ('正确', 'A', 'a'):
                ans = 'A'
            elif a in ('错误', 'B', 'b'):
                ans = 'B'
            else:
                ans = _exam_normalize_answer(a)
        q['answer'] = ans
        try:
            q['score'] = float(self.score_var.get().strip())
        except ValueError:
            q['score'] = 0.0
        q.setdefault('id', uuid.uuid4().hex)

    def _load_question(self, idx):
        if idx < 0 or idx >= len(self.questions):
            return
        q = self.questions[idx]
        self.current = idx
        self.loading = True
        qtype = q.get('type') or 'single'
        self.type_var.set(EXAM_TYPE_LABELS.get(qtype, '单选题'))
        score = q.get('score', 5)
        try:
            score_text = ('%g' % float(score))
        except (TypeError, ValueError):
            score_text = '0'
        self.score_var.set(score_text)
        self._set_text(self.qtext, str(q.get('title', '')))
        if qtype == 'truefalse':
            self._set_text(self.otext, '正确\n错误')
        elif qtype in ('single', 'multiple'):
            self._set_text(self.otext, '\n'.join(q.get('options') or []))
        else:
            self._set_text(self.otext, '')
        self.answer_var.set(str(q.get('answer', '') or ''))
        self.hint_label.configure(text=_exam_ishint(qtype))
        self.loading = False

    def _refresh_list(self, select=None):
        self.qlist.delete(0, 'end')
        for i, q in enumerate(self.questions):
            title = str(q.get('title', '')).replace('\n', ' ').strip()
            if len(title) > 26:
                title = title[:25] + '…'
            label = '%d. [%s] %s' % (i + 1, EXAM_TYPE_LABELS.get(q.get('type'), '题目'), title or '（未填写）')
            self.qlist.insert('end', label)
        total = 0.0
        for q in self.questions:
            try:
                total += float(q.get('score') or 0)
            except (TypeError, ValueError):
                pass
        self.total_label.configure(text='共 %d 题 · 总分 %g' % (len(self.questions), total))
        if select is None:
            select = self.current
        if not self.questions:
            self.current = -1
            self.loading = True
            self.type_var.set('单选题')
            self.score_var.set('5')
            self._set_text(self.qtext, '')
            self._set_text(self.otext, '')
            self.answer_var.set('')
            self.loading = False
            return
        select = max(0, min(int(select), len(self.questions) - 1))
        self.qlist.selection_clear(0, 'end')
        self.qlist.selection_set(select)
        self.qlist.see(select)
        self.current = select
        self._load_question(select)

    def _add_question(self):
        self._commit_current()
        self.questions.append(_exam_default_question())
        self._refresh_list(len(self.questions) - 1)

    def _delete_question(self):
        sel = self.qlist.curselection()
        if not sel:
            OfficialDialog.alert(self, '请先选择要删除的题目。', kind='info')
            return
        if len(self.questions) <= 1:
            OfficialDialog.alert(self, '试卷至少需要保留一道题目。', kind='info')
            return
        idx = sel[0]
        del self.questions[idx]
        self.current = min(idx, len(self.questions) - 1)
        self._refresh_list(self.current)

    def _move_question(self, delta):
        sel = self.qlist.curselection()
        if not sel:
            return
        idx = sel[0]
        new = idx + delta
        if new < 0 or new >= len(self.questions):
            return
        self._commit_current()
        self.questions[idx], self.questions[new] = self.questions[new], self.questions[idx]
        self._refresh_list(new)

    def _validate_exam(self):
        title = self.title_var.get().strip()
        if not title:
            return '请输入试卷名称。'
        try:
            duration = int(self.duration_var.get().strip())
        except ValueError:
            return '考试时间必须是 1 到 999 之间的整数分钟。'
        if duration < 1 or duration > 999:
            return '考试时间必须在 1 到 999 分钟之间。'
        if not self.questions:
            return '试卷至少需要一道题目。'
        for i, q in enumerate(self.questions):
            label = '第 %d 题' % (i + 1)
            if not str(q.get('title', '')).strip():
                return '请填写%s的题干。' % label
            try:
                score = float(q.get('score') or 0)
            except (TypeError, ValueError):
                score = 0
            if score <= 0:
                return '%s的分值必须大于 0。' % label
            qtype = q.get('type')
            answer = str(q.get('answer') or '').strip()
            if qtype in ('single', 'multiple'):
                opts = q.get('options') or []
                if len(opts) < 2:
                    return '%s至少需要两个选项。' % label
                allowed = ''.join(chr(65 + j) for j in range(len(opts)))
                letters = _exam_normalize_answer(answer)
                if not letters or any(ch not in allowed for ch in letters):
                    return '%s的参考答案不在选项字母范围内。' % label
                if qtype == 'single' and len(set(letters)) != 1:
                    return '%s是单选题，参考答案只能填一个选项字母。' % label
            elif qtype == 'truefalse':
                if answer not in ('A', 'B'):
                    return '%s是判断题，参考答案必须填 A 或 B。' % label
            elif qtype == 'fill' and not answer:
                return '%s是填空题，请填写参考答案。' % label
        return None

    def _save_exam(self):
        self._commit_current()
        error = self._validate_exam()
        if error:
            OfficialDialog.alert(self, error, kind='error')
            return
        exam = {
            'id': self.exam_id,
            'title': self.title_var.get().strip(),
            'duration': int(self.duration_var.get().strip()),
            'questions': copy.deepcopy(self.questions),
            'created_at': self.created_at,
            'source': 'local',
        }
        try:
            saved = EXAM_STORE.save_exam(exam)
        except Exception as e:
            OfficialDialog.alert(self, '保存试卷失败：%s' % e, kind='error')
            return
        self.exam_id = saved['id']
        if self.on_saved is not None:
            try:
                self.on_saved(saved)
            except Exception:
                logger.exception('[考试] 保存回调失败')
        OfficialDialog.alert(self, '试卷已保存。', kind='info')
        self.close()

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            self.destroy()
        except Exception:
            pass
        if getattr(self.app, 'exam_editor_window', None) is self:
            self.app.exam_editor_window = None


class ExamGradeWindow(tk.Toplevel):
    def __init__(self, parent, server, sid, on_saved=None):
        super().__init__(parent)
        self.parent = parent
        self.server = server
        self.sid = sid
        self.on_saved = on_saved
        self.closed = False
        self.score_vars = []
        self._build()
        self.title('评分 - ' + APP_TITLE)

    def _build(self):
        snap = self.server.snapshot()
        sub = next((x for x in snap['submissions'] if x['sid'] == self.sid), None)
        if sub is None:
            self.closed = True
            self.destroy()
            return
        self.sub = sub
        self.exam = snap['exam']
        self.configure(bg='#F0F0F0')
        self.title('评分 - ' + str(self.exam.get('title', '考试')))
        self.geometry('760x650')
        header = tk.Frame(self, bg=C_WHITE)
        header.pack(fill='x')
        tk.Label(header, text='评分 · %s' % sub.get('name', ''), bg=C_WHITE, fg='#2B4C6F',
                 font=FONTS.get('heading')).pack(side='left', padx=16, pady=10)
        tk.Label(header, text='学号：%s' % (sub.get('student_no') or '—'), bg=C_WHITE,
                 fg='#8A8F96', font=FONTS.get('small')).pack(side='left', pady=12)
        tk.Frame(self, bg='#DDDDDD', height=1).pack(fill='x')

        bottom = tk.Frame(self, bg='#F0F0F0')
        bottom.pack(side='bottom', fill='x', padx=14, pady=12)
        HoverButton(bottom, text='保存评分', font=FONTS.get('body'), bg='#F7FBFF',
                    hover_bg=C_BLUE_LIGHT, fg='#1F5FA8', padx=18, pady=5,
                    border_color='#7AA7D4', command=self._save).pack(side='right')
        HoverButton(bottom, text='关闭', font=FONTS.get('body'), bg='#F0F0F0',
                    hover_bg='#E3EEF8', fg='#444444', padx=18, pady=5,
                    border_color='#C9D3DD', command=self.close).pack(side='right', padx=(0, 8))

        holder = tk.Frame(self, bg='#F0F0F0')
        holder.pack(side='top', fill='both', expand=True, padx=14, pady=(10, 0))
        canvas = tk.Canvas(holder, bg='#F0F0F0', highlightthickness=0)
        scroll = ttk.Scrollbar(holder, orient='vertical', command=canvas.yview)
        self.inner = tk.Frame(canvas, bg='#F0F0F0')
        inner_id = canvas.create_window((0, 0), window=self.inner, anchor='nw')
        canvas.configure(yscrollcommand=scroll.set)
        canvas.pack(side='left', fill='both', expand=True)
        scroll.pack(side='right', fill='y')
        self.inner.bind('<Configure>', lambda e: canvas.configure(scrollregion=canvas.bbox('all')))
        canvas.bind('<Configure>', lambda e: canvas.itemconfigure(inner_id, width=e.width))

        for i, q in enumerate(self.exam.get('questions', [])):
            card = tk.Frame(self.inner, bg=C_WHITE, highlightbackground='#D5D9DD',
                            highlightthickness=1)
            card.pack(fill='x', pady=(0, 8))
            pad = tk.Frame(card, bg=C_WHITE)
            pad.pack(fill='x', padx=12, pady=9)
            tk.Label(pad, text='%d. [%s] %s（%g 分）' % (
                i + 1, EXAM_TYPE_LABELS.get(q.get('type'), '题目'),
                str(q.get('title', '')).replace('\n', ' '), float(q.get('score') or 0)),
                bg=C_WHITE, fg='#26384C', font=FONTS.get('body_b'), anchor='w',
                justify='left', wraplength=670).pack(fill='x')
            ans = _exam_student_answer_text(q, self.sub.get('answers', {}).get(str(i), ''))
            ref = str(q.get('answer', '') or '')
            tk.Label(pad, text='学生答案：' + ans, bg=C_WHITE, fg='#2B4C6F',
                     font=FONTS.get('small'), anchor='w', justify='left',
                     wraplength=670).pack(fill='x', pady=(5, 2))
            if q.get('type') == 'essay' and ref:
                tk.Label(pad, text='参考答案：' + ref, bg=C_WHITE, fg='#8A8F96',
                         font=FONTS.get('small'), anchor='w', justify='left',
                         wraplength=670).pack(fill='x', pady=(0, 2))
            row = tk.Frame(pad, bg=C_WHITE)
            row.pack(fill='x', pady=(5, 0))
            tk.Label(row, text='得分：', bg=C_WHITE, font=FONTS.get('small')).pack(side='left')
            var = tk.StringVar()
            score = self.sub.get('scores', [None] * len(self.exam.get('questions', [])))[i]
            if score is not None:
                try:
                    var.set('%g' % float(score))
                except (TypeError, ValueError):
                    var.set('')
            entry = tk.Entry(row, textvariable=var, width=8, font=FONTS.get('text'))
            _style_entry(entry)
            entry.pack(side='left', padx=(4, 4), ipady=2)
            tk.Label(row, text='/ %g' % float(q.get('score') or 0), bg=C_WHITE,
                     fg='#8A8F96', font=FONTS.get('small')).pack(side='left')
            self.score_vars.append((i, var, float(q.get('score') or 0)))

        self._center_parent()
        self.protocol('WM_DELETE_WINDOW', self.close)
        self.bind('<Escape>', lambda e: self.close())
        self.transient(self.parent)

    def _center_parent(self):
        try:
            self.update_idletasks()
            px, py = self.parent.winfo_rootx(), self.parent.winfo_rooty()
            pw, ph = self.parent.winfo_width(), self.parent.winfo_height()
            self.geometry('+%d+%d' % (px + max(0, (pw - 760) // 2), py + max(0, (ph - 650) // 2)))
        except Exception:
            pass

    def _save(self):
        scores = []
        for i, var, maximum in self.score_vars:
            text = var.get().strip()
            if not text:
                text = '0'
            try:
                value = float(text)
            except ValueError:
                OfficialDialog.alert(self, '第 %d 题分数不是有效数字。' % (i + 1), kind='error')
                return
            if value < 0 or value > maximum + 1e-6:
                OfficialDialog.alert(self, '第 %d 题分数应在 0 到 %g 之间。' % (i + 1, maximum), kind='error')
                return
            scores.append(value)
        ok, message = self.server.set_scores(self.sid, scores)
        if not ok:
            OfficialDialog.alert(self, message, kind='error')
            return
        if self.on_saved is not None:
            try:
                self.on_saved()
            except Exception:
                pass
        OfficialDialog.alert(self, '评分已保存。', kind='info')
        self.close()

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            self.destroy()
        except Exception:
            pass
        if getattr(self.parent, 'grade_window', None) is self:
            self.parent.grade_window = None


class ExamCenterWindow(tk.Toplevel):
    """本地网页考试中心：选择试卷、开始/停止、查看提交、评分和导出。"""

    def __init__(self, app):
        super().__init__(app.root)
        self.app = app
        self.closed = False
        self.server = None
        self.grade_window = None
        self.exams = []
        self.exam_ids = []
        self._selected_exam_id = None
        self._poll_id = None
        self.configure(bg='#F0F0F0')
        self.title('考试（本地网页） - ' + APP_TITLE)
        self.protocol('WM_DELETE_WINDOW', self.close)
        self._build_ui()
        self._reload_exams()
        self._poll()
        _center_window(self, app.root, 1060, 720)
        self.bind('<Escape>', lambda e: self.close())

    def _build_ui(self):
        header = tk.Frame(self, bg=C_WHITE)
        header.pack(fill='x')
        tk.Label(header, text='考试', bg=C_WHITE, fg='#2B4C6F',
                 font=FONTS.get('heading')).pack(side='left', padx=16, pady=10)
        tk.Label(header, text='本地网页考试 · 学生在浏览器答题（不兼容极域官方考试协议）',
                 bg=C_WHITE, fg='#8A8F96', font=FONTS.get('small')).pack(side='left', pady=12)
        tk.Frame(self, bg='#DDDDDD', height=1).pack(fill='x')

        top = tk.Frame(self, bg='#F0F0F0')
        top.pack(fill='x', padx=14, pady=(12, 6))
        tk.Label(top, text='试卷：', bg='#F0F0F0', font=FONTS.get('body')).pack(side='left')
        self.exam_combo = ttk.Combobox(top, state='readonly', width=54, font=FONTS.get('body'))
        self.exam_combo.pack(side='left', padx=(4, 8))
        self.exam_combo.bind('<<ComboboxSelected>>', lambda e: self._on_exam_selected())
        self.refresh_btn = HoverButton(top, text='刷新', font=FONTS.get('body'), bg='#F0F0F0',
                                       hover_bg='#E3EEF8', fg='#444444', padx=10, pady=4,
                                       border_color='#C9D3DD', command=lambda: self._reload_exams(self._selected_exam_id))
        self.refresh_btn.pack(side='left', padx=(0, 6))
        self.edit_btn = HoverButton(top, text='编辑选中试卷', font=FONTS.get('body'), bg='#F0F0F0',
                                    hover_bg='#E3EEF8', fg='#444444', padx=10, pady=4,
                                    border_color='#C9D3DD', command=self._open_editor)
        self.edit_btn.pack(side='left', padx=(0, 6))
        self.new_btn = HoverButton(top, text='新建试卷...', font=FONTS.get('body'), bg='#F0F0F0',
                                   hover_bg='#E3EEF8', fg='#444444', padx=10, pady=4,
                                   border_color='#C9D3DD', command=self._new_exam)
        self.new_btn.pack(side='left')

        self.info_label = tk.Label(self, text='', bg='#F0F0F0', fg='#66788D',
                                   font=FONTS.get('small'), anchor='w', justify='left')
        self.info_label.pack(fill='x', padx=16, pady=(0, 6))
        self.status_label = tk.Label(self, text='', bg='#F0F0F0', fg='#8A6A00',
                                     font=FONTS.get('body'), anchor='w', justify='left')
        self.status_label.pack(fill='x', padx=16, pady=(0, 4))

        urlrow = tk.Frame(self, bg='#F0F0F0')
        urlrow.pack(fill='x', padx=14, pady=(0, 6))
        tk.Label(urlrow, text='学生访问网址：', bg='#F0F0F0', font=FONTS.get('body')).pack(side='left')
        self.url_var = tk.StringVar()
        url_entry = tk.Entry(urlrow, textvariable=self.url_var, state='readonly', font=FONTS.get('text'),
                             readonlybackground='#F7F9FB', relief='flat', bd=0,
                             highlightthickness=1, highlightbackground='#C9D3DD')
        url_entry.pack(side='left', fill='x', expand=True, padx=(4, 8), ipady=3)
        self.copy_btn = HoverButton(urlrow, text='复制网址', font=FONTS.get('small'), bg='#F0F0F0',
                                    hover_bg='#E3EEF8', fg='#444444', padx=9, pady=3,
                                    border_color='#C9D3DD', command=self._copy_url)
        self.copy_btn.pack(side='left')

        actions = tk.Frame(self, bg='#F0F0F0')
        actions.pack(fill='x', padx=14, pady=(0, 8))
        self.start_btn = HoverButton(actions, text='开始考试', font=FONTS.get('body'), bg='#F7FBFF',
                                     hover_bg=C_BLUE_LIGHT, fg='#1F5FA8', padx=16, pady=5,
                                     border_color='#7AA7D4', command=self._start_exam)
        self.start_btn.pack(side='left', padx=(0, 8))
        self.stop_btn = HoverButton(actions, text='停止考试并收卷', font=FONTS.get('body'), bg='#F0F0F0',
                                    hover_bg='#E3EEF8', fg='#444444', padx=14, pady=5,
                                    border_color='#C9D3DD', command=self._stop_exam)
        self.stop_btn.pack(side='left', padx=(0, 8))
        self.grade_btn = HoverButton(actions, text='给选中的学生评分', font=FONTS.get('body'),
                                     bg='#F0F0F0', hover_bg='#E3EEF8', fg='#444444', padx=14, pady=5,
                                     border_color='#C9D3DD', command=self._grade_selected)
        self.grade_btn.pack(side='left', padx=(0, 8))
        self.export_btn = HoverButton(actions, text='导出成绩 CSV', font=FONTS.get('body'),
                                      bg='#F0F0F0', hover_bg='#E3EEF8', fg='#444444', padx=14, pady=5,
                                      border_color='#C9D3DD', command=self._export_csv)
        self.export_btn.pack(side='left')

        table_frame = tk.Frame(self, bg=C_WHITE, highlightbackground='#D5D9DD', highlightthickness=1)
        table_frame.pack(fill='both', expand=True, padx=14, pady=(0, 8))
        columns = ('name', 'student_no', 'state', 'progress', 'submitted_at', 'score')
        self.tree = ttk.Treeview(table_frame, columns=columns, show='headings', height=12)
        for col, text, width in (('name', '姓名', 120), ('student_no', '学号', 100),
                                 ('state', '状态', 90), ('progress', '已答', 60),
                                 ('submitted_at', '提交时间', 150), ('score', '得分', 110)):
            self.tree.heading(col, text=text)
            self.tree.column(col, width=width, anchor='center' if col != 'name' else 'w')
        scroll = ttk.Scrollbar(table_frame, orient='vertical', command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side='left', fill='both', expand=True, padx=(0, 0))
        scroll.pack(side='right', fill='y')
        self.tree.bind('<Double-1>', lambda e: self._grade_selected())

        tk.Label(self, text='学生在同一局域网内用浏览器打开上面的网址；考试结束后结果会自动保存到 exams/results/。',
                 bg='#F0F0F0', fg='#8A8F96', font=FONTS.get('small')).pack(fill='x', padx=16, pady=(0, 8))
        self._refresh_controls()

    def _reload_exams(self, preserve=None):
        self.exams = EXAM_STORE.list_exams()
        self.exam_ids = [e.get('id') for e in self.exams]
        labels = []
        for e in self.exams:
            labels.append('%s（%d 题 / %s 分钟）' % (
                e.get('title') or '未命名试卷', len(e.get('questions') or []),
                e.get('duration') or 0))
        self.exam_combo['values'] = labels
        current_id = preserve or self._selected_exam_id
        if current_id in self.exam_ids:
            idx = self.exam_ids.index(current_id)
        elif self.exam_ids:
            idx = 0
        else:
            idx = -1
        if idx >= 0:
            self.exam_combo.current(idx)
            self._selected_exam_id = self.exam_ids[idx]
        else:
            self.exam_combo.set('')
            self._selected_exam_id = None
        self._on_exam_selected()

    def _selected_exam(self):
        idx = self.exam_combo.current()
        if idx < 0 or idx >= len(self.exams):
            return None
        return self.exams[idx]

    def _on_exam_selected(self):
        idx = self.exam_combo.current()
        if 0 <= idx < len(self.exams):
            self._selected_exam_id = self.exams[idx].get('id')
            exam = self.exams[idx]
            total = 0.0
            for q in exam.get('questions', []):
                try:
                    total += float(q.get('score') or 0)
                except (TypeError, ValueError):
                    pass
            self.info_label.configure(text='%s · %d 题 · %s 分钟 · 总分 %g' % (
                exam.get('title') or '未命名试卷', len(exam.get('questions') or []),
                exam.get('duration') or 0, total))
        else:
            self._selected_exam_id = None
            self.info_label.configure(text='还没有试卷。请点击“新建试卷”创建一份本地试卷。')
        self._refresh_controls()

    def _refresh_controls(self):
        has_exam = self._selected_exam() is not None
        has_server = self.server is not None
        active = has_server and self.server.active
        subs = []
        if has_server:
            try:
                subs = self.server.snapshot()['submissions']
            except Exception:
                subs = []
        self.exam_combo.configure(state='disabled' if has_server else 'readonly')
        self.refresh_btn.set_enabled(not active)
        self.edit_btn.set_enabled(not has_server and has_exam)
        self.new_btn.set_enabled(not has_server)
        self.start_btn.set_enabled(not has_server and has_exam)
        self.stop_btn.set_enabled(active)
        self.grade_btn.set_enabled(bool(subs))
        self.export_btn.set_enabled(bool(subs))
        self.copy_btn.set_enabled(has_server)

    def _copy_url(self):
        if self.server is None or not self.server.url:
            OfficialDialog.alert(self, '请先开始考试。', kind='info')
            return
        try:
            self.clipboard_clear()
            self.clipboard_append(self.server.url)
            OfficialDialog.alert(self, '学生访问网址已复制。\n\n' + self.server.url, kind='info')
        except Exception as e:
            OfficialDialog.alert(self, '复制失败：%s' % e, kind='error')

    def _start_exam(self):
        if self.server is not None:
            OfficialDialog.alert(self, '当前窗口已有考试会话。请关闭并重新打开考试中心后再开始新考试。', kind='info')
            return
        exam = self._selected_exam()
        if exam is None:
            OfficialDialog.alert(self, '请先选择或创建一份试卷。', kind='info')
            return
        if not exam.get('questions'):
            OfficialDialog.alert(self, '试卷没有题目，无法开始考试。', kind='error')
            return
        try:
            server = ExamServer(exam, EXAM_STORE, base_port=EXAM_HTTP_PORT, url_host=ip)
            url = server.start_http()
        except Exception as e:
            OfficialDialog.alert(self, '启动考试网页失败：%s' % e, kind='error')
            logger.error('[考试] 启动网页服务失败：%s', e, exc_info=True)
            return
        self.server = server
        self.url_var.set(url)
        logger.info('[考试] 开始本地网页考试：%s，%s', exam.get('title'), url)
        self._refresh_controls()
        self._refresh_table(server.snapshot())
        self._update_status(server.snapshot())

    def _stop_exam(self):
        if self.server is None or not self.server.active:
            return
        if not OfficialDialog.confirm(self, '确定要停止考试并收卷吗？停止后学生将无法继续提交。', kind='question'):
            return
        try:
            self.server.stop()
        except Exception as e:
            logger.error('[考试] 停止考试失败：%s', e, exc_info=True)
        self._update_status(self.server.snapshot())
        self._refresh_table(self.server.snapshot())
        self._refresh_controls()
        logger.info('[考试] 已停止考试')

    def _open_editor(self):
        if self.server is not None:
            OfficialDialog.alert(self, '已有考试会话，不能编辑试卷。请关闭本窗口后重新打开。', kind='info')
            return
        exam = self._selected_exam()
        if exam is None:
            return
        self.app.open_exam_editor(exam=copy.deepcopy(exam))

    def _new_exam(self):
        if self.server is not None:
            OfficialDialog.alert(self, '已有考试会话，不能新建试卷。请关闭本窗口后重新打开。', kind='info')
            return
        self.app.open_exam_editor(exam=None)

    def _on_exam_saved(self, exam):
        self._reload_exams(preserve=exam.get('id'))

    def _grade_selected(self):
        if self.server is None:
            OfficialDialog.alert(self, '请先开始并提交考试。', kind='info')
            return
        sel = self.tree.selection()
        if not sel:
            try:
                focus = self.tree.focus()
            except Exception:
                focus = ''
            if focus:
                sel = (focus,)
        if not sel:
            OfficialDialog.alert(self, '请先在列表中选择一位学生。', kind='info')
            return
        if self.grade_window is not None:
            try:
                self.grade_window.lift()
                return
            except Exception:
                self.grade_window = None
        self.grade_window = ExamGradeWindow(self, self.server, sel[0], on_saved=self._refresh_table_from_server)

    def _refresh_table_from_server(self):
        if self.server is not None:
            snap = self.server.snapshot()
            self._refresh_table(snap)

    def _update_status(self, snap):
        if self.server is None:
            self.status_label.configure(text='尚未开始考试。选择试卷后点击“开始考试”，然后把学生访问网址发给学生。')
            self.url_var.set('')
            return
        self.url_var.set(self.server.url or '')
        if snap.get('active'):
            remain = snap.get('remaining', 0)
            if remain > 0:
                m, s = divmod(int(remain), 60)
                self.status_label.configure(text='考试进行中 · 剩余 %02d:%02d · 已收到 %d 份答卷' % (
                    m, s, len(snap.get('submissions', []))), fg='#1B7F4B')
            else:
                self.status_label.configure(text='考试时间已到（学生端已停止提交），请点击“停止考试并收卷”。', fg='#B33A34')
        else:
            self.status_label.configure(text='考试已结束，可以给选中的学生评分或导出成绩。', fg='#8A6A00')

    def _refresh_table(self, snap):
        try:
            selected = self.tree.selection()
        except Exception:
            selected = ()
        try:
            self.tree.delete(*self.tree.get_children())
        except Exception:
            pass
        for sub in sorted(snap.get('submissions', []), key=lambda s: (str(s.get('name', '')), str(s.get('student_no', '')))):
            answers = sub.get('answers') or {}
            answered = sum(1 for value in answers.values() if str(value).strip())
            n = len(snap.get('exam', {}).get('questions', []))
            submitted = bool(sub.get('submitted'))
            pending = self.server.pending_grade(sub, n) if self.server is not None else False
            state = '已提交' if submitted else '答题中'
            if submitted and pending:
                state = '待评分'
            total = self.server.total_score(sub) if self.server is not None else 0
            score_text = '—'
            if submitted:
                score_text = ('%g' % total) + ('（待评）' if pending else '')
            self.tree.insert('', 'end', iid=sub['sid'], values=(
                sub.get('name', ''), sub.get('student_no', ''), state,
                '%d/%d' % (answered, n), _exam_time_text(sub.get('submitted_at')), score_text))
        if selected:
            for iid in selected:
                try:
                    if self.tree.exists(iid):
                        self.tree.selection_add(iid)
                except Exception:
                    pass
        self._update_status(snap)

    def _export_csv(self):
        if self.server is None:
            OfficialDialog.alert(self, '还没有考试结果。', kind='info')
            return
        snap = self.server.snapshot()
        if not snap.get('submissions'):
            OfficialDialog.alert(self, '还没有学生提交答卷。', kind='info')
            return
        exam = snap.get('exam', {})
        default = (exam.get('title') or '考试') + '-成绩.csv'
        default = re.sub(r'[\\/:*?"<>|]', '_', default)
        try:
            path = filedialog.asksaveasfilename(
                parent=self, title='导出成绩', defaultextension='.csv',
                initialdir=EXAM_STORE.exports_dir, initialfile=default,
                filetypes=[('CSV 文件', '*.csv'), ('所有文件', '*.*')])
        except Exception as e:
            OfficialDialog.alert(self, '打开保存对话框失败：%s' % e, kind='error')
            return
        if not path:
            return
        questions = exam.get('questions', [])
        try:
            with open(path, 'w', encoding='utf-8-sig', newline='') as fh:
                writer = csv.writer(fh)
                header = ['姓名', '学号', '状态', '提交时间', '总分']
                header += ['第%d题得分' % (i + 1) for i in range(len(questions))]
                writer.writerow(header)
                for sub in snap.get('submissions', []):
                    row = [sub.get('name', ''), sub.get('student_no', ''),
                           '已提交' if sub.get('submitted') else '答题中',
                           _exam_time_text(sub.get('submitted_at')),
                           '%g' % self.server.total_score(sub)]
                    scores = sub.get('scores') or [None] * len(questions)
                    for i in range(len(questions)):
                        value = scores[i] if i < len(scores) else None
                        row.append('' if value is None else '%g' % float(value))
                    writer.writerow(row)
        except Exception as e:
            OfficialDialog.alert(self, '导出成绩失败：%s' % e, kind='error')
            return
        OfficialDialog.alert(self, '成绩已导出：\n' + path, kind='info')

    def _poll(self):
        if self.closed:
            return
        try:
            if self.server is not None:
                snap = self.server.snapshot()
                self._refresh_table(snap)
                self._refresh_controls()
        except Exception:
            logger.error('[考试窗口] 刷新失败：%s', _traceback.format_exc())
        try:
            self._poll_id = self.after(500, self._poll)
        except Exception:
            pass

    def close(self):
        if self.closed:
            return
        if self.server is not None and self.server.active:
            if not getattr(self.app, 'closing', False):
                if not OfficialDialog.confirm(self, '考试正在进行中，关闭窗口将停止考试。确定关闭吗？', kind='question'):
                    return
            try:
                self.server.stop()
            except Exception:
                pass
        self.closed = True
        try:
            if self._poll_id is not None:
                self.after_cancel(self._poll_id)
        except Exception:
            pass
        if self.grade_window is not None:
            try:
                self.grade_window.close()
            except Exception:
                pass
            self.grade_window = None
        try:
            self.destroy()
        except Exception:
            pass
        if getattr(self.app, 'exam_window', None) is self:
            self.app.exam_window = None


# -------------------- 接入 TeacherGui --------------------
def _gui_open_exam_editor(self, exam=None):
    if getattr(self, 'exam_editor_window', None) is not None:
        try:
            self.exam_editor_window.lift()
            self.exam_editor_window.focus_set()
            return
        except Exception:
            self.exam_editor_window = None
    self.exam_editor_window = ExamEditorWindow(self, exam=exam, on_saved=self._exam_editor_saved)


def _gui_exam_editor_saved(self, exam):
    win = getattr(self, 'exam_window', None)
    if win is not None:
        try:
            win._on_exam_saved(exam)
        except Exception:
            pass


def _gui_open_exam_window(self):
    if getattr(self, 'exam_window', None) is not None:
        try:
            self.exam_window.lift()
            self.exam_window.focus_set()
            return
        except Exception:
            self.exam_window = None
    self.exam_window = ExamCenterWindow(self)


TeacherGui.open_exam_editor = _gui_open_exam_editor
TeacherGui._exam_editor_saved = _gui_exam_editor_saved
TeacherGui.open_exam_window = _gui_open_exam_window


# -------------------- 软件激活（后端激活 + 启动强制门禁） --------------------
# 后端地址可通过环境变量 JIYU_ACTIVATION_URL 覆盖（用于本地测试）。
ACTIVATION_API_BASE = os.environ.get('JIYU_ACTIVATION_URL', 'https://47.114.45.64:8443').rstrip('/')
ACTIVATION_APP_VERSION = '1.0.0'
ACTIVATION_STATE_DIR = os.path.join(os.path.expanduser('~'), '.jiyu_teacher_activation')
ACTIVATION_STATE_FILE = os.path.join(ACTIVATION_STATE_DIR, 'state.json')
ACTIVATION_FEATURE_SCREEN = 'screen_broadcast'
ACTIVATION_CA_PEM = r'''-----BEGIN CERTIFICATE-----
MIIFkzCCA3ugAwIBAgIUJ3vEWZAqyWiyAGr9iAJe6CewOQUwDQYJKoZIhvcNAQEL
BQAwUTEsMCoGA1UEAwwjSmlZdSBUZWFjaGVyIEdVSSBBY3RpdmF0aW9uIFJvb3Qg
Q0ExITAfBgNVBAoMGEppWXUgVGVhY2hlciBHVUkgUHJvamVjdDAeFw0yNjEyMjYw
MzM5MjFaFw0zNjEyMjMwMzM5MjFaMFExLDAqBgNVBAMMI0ppWXUgVGVhY2hlciBH
VUkgQWN0aXZhdGlvbiBSb290IENBMSEwHwYDVQQKDBhKaVl1IFRlYWNoZXIgR1VJ
IFByb2plY3QwggIiMA0GCSqGSIb3DQEBAQUAA4ICDwAwggIKAoICAQC4i5XZuW9b
oDvi48O58j+wH1OkdylzpT/CIGRI8/k+IDIjeWDilXCsX5pPpXg+Qq3pivqry6K1
tVhTrNBHeOoFOMas/AIvkDbIAO1wnkdcLaAgjgXqisZP4b4UyRrj7hBxvk8VStnq
Ux8HnQANiNIk+lKwC3Ix5sCbpPe3SQCg3L7Av22UtwZDRHoekgbtz7nE5p0dnWnq
7TTQaXq8+3Xs4DEv5ul15YVyI6pDlebP/8YGS/y34sSZwcb99+q8vgpHqlbcajc1
522cpPHVm3q4n9m/xajAgNboamXvLNJo7mxNb+gOZ2heMIZ/YRkHkoxSGATwz1IP
pXBOlWEQ0LSxgfGsVwOB6grQyehJVj1jpMeU4NedqefWwIYXO1APBs2KQin+PUJ+
SQqCMMrvVY92fAH6yAWQeayT6cSCzL338DI5zRVX5AeRsMPsru/4JcPESiBSpniy
uu+2WYLzgoBBEwqGLXZ9VUzV5bs0hz3vgx8zDxkZcsN5DNofyzItuLJLRE7BSSRK
2YjHbRZ+My7HaT//t+zzzR5y9f9emCh0MRmEVK0jshBIOOMOcwmbZWtg1avTadkK
fqAlr/s4Lmt7vMeAuX6cBkH4rMRWuDxWFPVnGAGdIBr4e/yReWWLjjdyBLpyiCxt
w6YsHWWGgyubspM6uBVhj1D4AfHG1sFUDQIDAQABo2MwYTAdBgNVHQ4EFgQU/9Gg
VOeN/n5/MrSgJoudV+4a2VowHwYDVR0jBBgwFoAU/9GgVOeN/n5/MrSgJoudV+4a
2VowDwYDVR0TAQH/BAUwAwEB/zAOBgNVHQ8BAf8EBAMCAQYwDQYJKoZIhvcNAQEL
BQADggIBAH8atX/WnsSu48uoUzfDMRZJFNzCBTVX0KXxy107IYmmOIkgFfcyfODU
qBu24DQ/wTHly/fbtrNS65U8JZLi1Y3l0hEjUHbMEsFR1cJIvwIZwbGd0H2UMB/G
qlJj9TmWInwNxlXmw5rXiikDnB3a/lOCXBPneSvovluNHtUNJfd9uKkI156LZosk
yqbrg8Wr2GcaminsZmBqsTSLLJUPSY8SbCXdPL9vH2KSjTXwTd4tGUUKov7r5q8n
SMHL/emLq1fhX3IVufR/gan0VzkGggMDV8uaIcTyUIke8l6L3bZ1PpMf4QHuiEkc
b0BR/eBtwxfJUhs7iQUohnsyb9AomvGPIOMTSkDCAQEcLlcIkFwFkzrmF5HoyX3N
NjrrDr/IBrgPC6+6A5HtIvuMBsgmafmZpH9WfZckJEAI7Wthufqyq4ZsRLqRDOV6
IAyOvXlkrDWiWRl3Jqp4cOBXeQAw3Ou8YxtcIN+IupV/wnWisC9TIePc62A00p0j
tzE14JlTPi2GxLBlbPkRnIU4ZLDH+ujxeFQewBSuZVEneg4SXiVD1SommJne+n5d
UJIVzFC6VZmd3LP2ZmLaZE/3wReI73BVrT2VufxPia1IXkRanET9+jBeJbnYHzuY
dcGo0O7SSDZlCzkfShKEZbRgktLCY/YO3n9BVEebOyxjRdIDGIkN
-----END CERTIFICATE-----
'''


def _activation_machine_guid():
    """读取稳定的系统机器标识（不可用时返回空字符串）。"""
    try:
        if os.name == 'nt':
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                r'SOFTWARE\Microsoft\Cryptography') as key:
                value, _typ = winreg.QueryValueEx(key, 'MachineGuid')
                return str(value)
        if sys.platform == 'darwin':
            out = subprocess.check_output(
                ['ioreg', '-rd1', '-c', 'IOPlatformExpertDevice'], timeout=4)
            if isinstance(out, bytes):
                out = out.decode('utf-8', 'ignore')
            m = re.search(r'"IOPlatformUUID"\s*=\s*"([^"]+)"', out)
            if m:
                return m.group(1)
        else:
            for path in ('/etc/machine-id', '/var/lib/dbus/machine-id'):
                try:
                    with open(path, 'r', encoding='utf-8') as fh:
                        value = fh.read().strip()
                    if value:
                        return value
                except OSError:
                    pass
    except Exception:
        pass
    return ''


def _activation_make_device_id():
    guid = _activation_machine_guid()
    parts = [
        guid,
        socket.gethostname(),
        sys.platform,
        format(uuid.getnode(), '012x'),
    ]
    return hashlib.sha256('|'.join(parts).encode('utf-8')).hexdigest()[:32].upper()


class ActivationManager:
    """管理激活凭证、设备码和在线验证。

    注意：客户端只保存并发送服务端签发的 token，不自行信任本地缓存的激活结果；
    屏幕广播必须在本进程启动后向激活服务器验证成功才会解锁。
    """

    def __init__(self):
        self.lock = threading.RLock()
        self.state = 'unactivated'
        self.message = '未激活'
        self.token = None
        self.features = []
        self.verified = False
        self.last_verified_at = None
        self.license_expires_at = None
        self.device_id = ''
        self._ssl_ctx = None
        self._load_state()

    # ---------- 本地状态 ----------
    def _load_state(self):
        data = {}
        try:
            with open(ACTIVATION_STATE_FILE, 'r', encoding='utf-8') as fh:
                data = json.load(fh)
        except Exception:
            data = {}
        device_id = str(data.get('device_id') or '').strip()
        if not device_id:
            device_id = _activation_make_device_id()
        self.device_id = device_id
        self.token = (data.get('token') or '').strip() or None
        self.last_verified_at = data.get('last_verified_at')
        self.license_expires_at = data.get('license_expires_at')
        if self.token:
            self.state = 'unverified'
            self.message = '尚未验证激活状态'
        else:
            self.state = 'unactivated'
            self.message = '未激活'
        self.verified = False
        self.features = []
        self._save_state_locked()

    def _save_state_locked(self):
        try:
            os.makedirs(ACTIVATION_STATE_DIR, mode=0o700, exist_ok=True)
            payload = {
                'device_id': self.device_id,
                'api_base': ACTIVATION_API_BASE,
                'token': self.token or '',
                'features': list(self.features),
                'last_verified_at': self.last_verified_at,
                'license_expires_at': self.license_expires_at,
            }
            tmp = ACTIVATION_STATE_FILE + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=2)
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, ACTIVATION_STATE_FILE)
        except Exception as e:
            logger.warning('[激活] 保存本地激活状态失败：%s', e)

    # ---------- HTTP ----------
    def _ssl_context(self):
        if self._ssl_ctx is None:
            self._ssl_ctx = ssl.create_default_context(cadata=ACTIVATION_CA_PEM)
        return self._ssl_ctx

    def _request(self, path, payload, timeout=10):
        body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        req = urllib.request.Request(
            ACTIVATION_API_BASE + path,
            data=body,
            method='POST',
            headers={
                'Content-Type': 'application/json; charset=utf-8',
                'Accept': 'application/json',
                'User-Agent': 'JiYuTeacherGUI/' + ACTIVATION_APP_VERSION,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=self._ssl_context()) as resp:
                raw = resp.read().decode('utf-8', 'replace')
                try:
                    data = json.loads(raw) if raw else {}
                except Exception:
                    data = {}
                return resp.status, data if isinstance(data, dict) else {}
        except urllib.error.HTTPError as e:
            try:
                raw = e.read().decode('utf-8', 'replace')
                data = json.loads(raw) if raw else {}
            except Exception:
                data = {}
            if not isinstance(data, dict):
                data = {}
            data.setdefault('ok', False)
            data.setdefault('message', '激活服务器返回 HTTP %s' % e.code)
            return e.code, data
        except urllib.error.URLError as e:
            reason = getattr(e, 'reason', e)
            return None, {'ok': False, 'code': 'network_error',
                          'message': '无法连接激活服务器：%s' % reason}
        except Exception as e:
            return None, {'ok': False, 'code': 'network_error',
                          'message': '激活请求失败：%s' % e}

    # ---------- 操作 ----------
    def activate(self, license_key):
        key = (license_key or '').strip()
        if not key:
            return {'ok': False, 'code': 'empty', 'message': '请输入激活码'}
        status, data = self._request('/api/activate', {
            'license_key': key,
            'device_id': self.device_id,
            'device_name': socket.gethostname(),
            'app_version': ACTIVATION_APP_VERSION,
        })
        ok = bool(data.get('ok')) and status == 200
        with self.lock:
            if ok:
                self.token = data.get('token') or None
                self.features = list(data.get('features') or [])
                self.verified = bool(self.token) and ACTIVATION_FEATURE_SCREEN in self.features
                self.state = 'activated' if self.verified else 'invalid'
                self.message = data.get('message') or '激活成功'
                self.last_verified_at = datetime.datetime.now().isoformat(timespec='seconds')
                lic = data.get('license') or {}
                self.license_expires_at = lic.get('expires_at')
                self._save_state_locked()
                logger.info('[激活] 激活成功，设备码=%s…，功能=%s', self.device_id[:8], self.features)
            else:
                # 已经处于有效激活状态时，输入错误的新激活码不应把当前激活踢掉。
                if not self.verified:
                    self.verified = False
                    self.features = []
                    self.state = 'invalid'
                self.message = data.get('message') or '激活失败'
                logger.warning('[激活] 激活失败：%s', self.message)
        return data

    def verify(self):
        with self.lock:
            token = self.token
            device_id = self.device_id
        if not token:
            with self.lock:
                self.verified = False
                self.features = []
                self.state = 'unactivated'
                self.message = '未激活'
            return self.snapshot()
        status, data = self._request('/api/verify', {'token': token, 'device_id': device_id})
        ok = bool(data.get('ok')) and status == 200
        with self.lock:
            if ok:
                self.features = list(data.get('features') or [])
                self.verified = ACTIVATION_FEATURE_SCREEN in self.features
                self.state = 'activated' if self.verified else 'invalid'
                self.message = data.get('message') or '验证成功'
                self.last_verified_at = datetime.datetime.now().isoformat(timespec='seconds')
                lic = data.get('license') or {}
                self.license_expires_at = lic.get('expires_at')
                self._save_state_locked()
                logger.info('[激活] 验证成功，功能=%s', self.features)
            else:
                self.verified = False
                self.features = []
                code = data.get('code') or ''
                if code == 'network_error' or status is None:
                    self.state = 'offline'
                else:
                    self.state = 'invalid'
                self.message = data.get('message') or '激活验证失败'
                logger.warning('[激活] 验证失败：%s', self.message)
        return self.snapshot()

    def verify_async(self, callback=None):
        with self.lock:
            if not self.token:
                self.state = 'unactivated'
                self.verified = False
                self.features = []
                self.message = '未激活'
                snap = self._snapshot_locked()
                start_thread = False
            else:
                self.state = 'unverified'
                self.message = '正在验证激活状态…'
                snap = None
                start_thread = True
            if start_thread:
                threading.Thread(target=self._verify_worker, args=(callback,),
                                 name='activation-verify', daemon=True).start()
        if not start_thread and callback is not None:
            try:
                callback(snap)
            except Exception:
                pass

    def _verify_worker(self, callback):
        try:
            snap = self.verify()
        except Exception as e:
            logger.error('[激活] 后台验证异常：%s', e, exc_info=True)
            with self.lock:
                self.state = 'offline'
                self.verified = False
                self.message = '验证失败：%s' % e
                snap = self._snapshot_locked()
        if callback is not None:
            try:
                callback(snap)
            except Exception:
                pass

    # ---------- 状态 ----------
    def _snapshot_locked(self):
        label = {
            'activated': '已激活',
            'unverified': '验证中…',
            'verifying': '验证中…',
            'offline': '验证失败',
            'invalid': '未激活',
            'unactivated': '未激活',
        }.get(self.state, '未激活')
        return {
            'state': self.state,
            'verified': self.verified,
            'features': list(self.features),
            'message': self.message,
            'label': label,
            'device_id': self.device_id,
            'token': self.token,
            'last_verified_at': self.last_verified_at,
            'license_expires_at': self.license_expires_at,
            'api_base': ACTIVATION_API_BASE,
        }

    def snapshot(self):
        with self.lock:
            return self._snapshot_locked()

    def feature_enabled(self, feature):
        with self.lock:
            return bool(self.verified and feature in self.features)


class ActivationWindow(tk.Toplevel):
    """软件激活窗口。输入有效激活码后才能进入主界面并使用全部功能。"""

    def __init__(self, app, startup_gate=False):
        super().__init__(app.root)
        self.app = app
        self.closed = False
        self.busy = False
        self.startup_gate = bool(startup_gate)
        self.manager = app.activation_manager
        self._pending = queue.Queue()
        self._poll_id = None
        self.configure(bg='#F0F0F0')
        self.title('软件激活 - ' + APP_TITLE)
        self.protocol('WM_DELETE_WINDOW', self.close)
        if not self.startup_gate:
            try:
                self.transient(app.root)
            except Exception:
                pass

        header = tk.Frame(self, bg=C_WHITE)
        header.pack(fill='x')
        tk.Label(header, text='软件激活', bg=C_WHITE, fg='#2B4C6F',
                 font=FONTS.get('heading')).pack(side='left', padx=16, pady=10)
        tk.Label(header, text='激活后可使用全部功能', bg=C_WHITE, fg='#8A8F96',
                 font=FONTS.get('small')).pack(side='left', pady=12)
        tk.Frame(self, bg='#DDDDDD', height=1).pack(fill='x')

        body = tk.Frame(self, bg=C_WHITE, highlightbackground='#D5D9DD',
                        highlightthickness=1)
        body.pack(fill='x', padx=14, pady=(12, 8))
        pad = tk.Frame(body, bg=C_WHITE)
        pad.pack(fill='x', padx=16, pady=14)
        self.status_label = tk.Label(pad, text='', bg=C_WHITE, fg='#2B4C6F',
                                     font=FONTS.get('body_b'), anchor='w', justify='left')
        self.status_label.pack(fill='x', pady=(0, 10))

        row = tk.Frame(pad, bg=C_WHITE)
        row.pack(fill='x', pady=3)
        tk.Label(row, text='设备码：', bg=C_WHITE, font=FONTS.get('body')).pack(side='left')
        self.device_var = tk.StringVar(value=self.manager.device_id)
        self.device_entry = tk.Entry(row, textvariable=self.device_var, font=FONTS.get('text'),
                                     state='readonly', readonlybackground='#F7F9FB', bd=0)
        self.device_entry.configure(relief='flat', highlightthickness=1,
                                    highlightbackground='#D5D9DD')
        self.device_entry.pack(side='left', fill='x', expand=True, padx=(4, 8), ipady=3)
        HoverButton(row, text='复制', font=FONTS.get('body'), bg='#F7FBF8',
                    hover_bg='#E2F4E8', fg='#2E7D4F', padx=10, pady=3,
                    border_color='#9CCFB0', command=self._copy_device).pack(side='left')

        row = tk.Frame(pad, bg=C_WHITE)
        row.pack(fill='x', pady=(10, 3))
        tk.Label(row, text='激活码：', bg=C_WHITE, font=FONTS.get('body')).pack(side='left')
        self.key_var = tk.StringVar()
        self.key_entry = tk.Entry(row, textvariable=self.key_var, font=FONTS.get('text'))
        _style_entry(self.key_entry)
        self.key_entry.pack(side='left', fill='x', expand=True, padx=(4, 0), ipady=3)
        self.key_entry.bind('<Return>', lambda e: self._start_activate())

        self.message_label = tk.Label(self, text='', bg='#F0F0F0', fg='#777777',
                                      font=FONTS.get('small'), anchor='w', justify='left',
                                      wraplength=540)
        self.message_label.pack(fill='x', padx=16, pady=(0, 4))
        note = ('激活码由管理员提供，每台设备首次激活后会绑定。激活成功后自动进入主界面；'
                '激活前无法使用主界面的任何功能。')
        tk.Label(self, text=note, bg='#F0F0F0', fg='#8A8F96', font=FONTS.get('small'),
                 anchor='w', justify='left', wraplength=540).pack(fill='x', padx=16, pady=(0, 8))

        btns = tk.Frame(self, bg='#F0F0F0')
        btns.pack(fill='x', padx=14, pady=(0, 12))
        self.activate_btn = HoverButton(btns, text='立即激活', font=FONTS.get('body'),
                                        bg='#F7FBFF', hover_bg=C_BLUE_LIGHT, fg='#1F5FA8',
                                        padx=16, pady=5, border_color='#7AA7D4',
                                        command=self._start_activate)
        self.activate_btn.pack(side='left', padx=(0, 8))
        self.verify_btn = HoverButton(btns, text='重新验证', font=FONTS.get('body'),
                                      bg='#F0F0F0', hover_bg='#E3EEF8', fg='#444444',
                                      padx=14, pady=5, border_color='#C9D3DD',
                                      command=self._start_verify)
        self.verify_btn.pack(side='left', padx=(0, 8))
        HoverButton(btns, text=('退出' if self.startup_gate else '关闭'), font=FONTS.get('body'),
                    bg='#F0F0F0', hover_bg='#E3EEF8', fg='#444444', padx=18, pady=5,
                    border_color='#AEBBC8', command=self.close).pack(side='right')

        _center_window(self, app.root, 600, 420)
        self.bind('<Escape>', lambda e: self.close())
        self._refresh_from_manager()
        self._poll_pending()

    def _copy_device(self):
        try:
            self.clipboard_clear()
            self.clipboard_append(self.manager.device_id)
            self.message_label.configure(text='设备码已复制。', fg='#2E7D4F')
        except Exception:
            pass

    def _refresh_from_manager(self):
        snap = self.manager.snapshot()
        state = snap['state']
        if state == 'activated':
            text = '已激活 · 全部功能已解锁'
            color = '#1B7F4B'
        elif state in ('verifying', 'unverified'):
            text = '正在验证激活状态…'
            color = '#8A6A00'
        elif state == 'offline':
            text = '无法验证激活状态'
            color = '#B33A34'
        elif state == 'invalid':
            text = '激活未通过'
            color = '#B33A34'
        else:
            text = '未激活 · 请先输入激活码'
            color = '#B26A00'
        self.status_label.configure(text=text, fg=color)
        msg = snap.get('message') or ''
        self.message_label.configure(text=msg, fg='#8A4B00' if state in ('offline', 'invalid') else '#777777')
        self.device_var.set(snap.get('device_id') or '')

    def _set_busy(self, busy, message=None):
        self.busy = busy
        try:
            self.activate_btn.set_enabled(not busy)
            self.verify_btn.set_enabled(not busy)
        except Exception:
            pass
        if message:
            self.message_label.configure(text=message, fg='#777777')

    def _start_activate(self):
        if self.busy:
            return
        key = self.key_var.get().strip()
        if not key:
            OfficialDialog.alert(self, '请输入激活码。', kind='info')
            return
        self._set_busy(True, '正在激活…')
        threading.Thread(target=self._activate_worker, args=(key,), daemon=True).start()

    def _activate_worker(self, key):
        result = self.manager.activate(key)
        self._pending.put(('activate', result))

    def _activate_done(self, result):
        if self.closed:
            return
        self._set_busy(False)
        if result.get('ok'):
            self.key_var.set('')
            self._refresh_from_manager()
            self.message_label.configure(text='激活成功，正在进入主界面…', fg='#2E7D4F')
            self.app._activation_success()
        else:
            self._refresh_from_manager()
            self.message_label.configure(text=result.get('message') or '激活失败', fg='#B33A34')

    def _start_verify(self):
        if self.busy:
            return
        self._set_busy(True, '正在验证…')
        self.manager.verify_async(lambda _snap: self._pending.put(('verify', _snap)))

    def _poll_pending(self):
        if self.closed:
            return
        try:
            while True:
                kind, payload = self._pending.get_nowait()
                if kind == 'activate':
                    self._activate_done(payload)
                elif kind == 'verify':
                    self._verify_finished()
        except queue.Empty:
            pass
        except Exception:
            pass
        try:
            self._poll_id = self.after(100, self._poll_pending)
        except Exception:
            pass

    def _verify_finished(self):
        if self.closed:
            return
        self._set_busy(False)
        self._refresh_from_manager()
        if self.manager.feature_enabled(ACTIVATION_FEATURE_SCREEN):
            self.app._activation_success()
        else:
            self.app._apply_activation_state()

    def close(self):
        if self.closed:
            return
        should_exit = (bool(getattr(self.app, '_startup_gated', False))
                       and not self.manager.feature_enabled(ACTIVATION_FEATURE_SCREEN))
        self.closed = True
        try:
            if self._poll_id is not None:
                self.after_cancel(self._poll_id)
        except Exception:
            pass
        try:
            self.destroy()
        except Exception:
            pass
        if getattr(self.app, 'activation_window', None) is self:
            self.app.activation_window = None
        if should_exit:
            try:
                self.app.close()
            except Exception:
                pass


# -------------------- 接入 TeacherGui --------------------
def _gui_apply_activation_state(self):
    snap = self.activation_manager.snapshot()
    label = getattr(self, 'activation_label', None)
    if label is not None:
        colors = {
            'activated': ('已激活', '#1B7F4B'),
            'verifying': ('验证中…', '#8A6A00'),
            'unverified': ('验证中…', '#8A6A00'),
            'offline': ('验证失败', '#B33A34'),
            'invalid': ('未激活', '#B33A34'),
        }
        text, color = colors.get(snap['state'], ('未激活', '#B26A00'))
        try:
            label.configure(text=text, fg=color)
        except Exception:
            pass
    locked = not (snap['verified'] and ACTIVATION_FEATURE_SCREEN in snap['features'])
    btn = getattr(self, 'tool_buttons', {}).get('broadcast') if hasattr(self, 'tool_buttons') else None
    if btn is not None:
        try:
            btn.set_locked(locked)
        except Exception:
            pass


def _gui_activation_verify_done(self, _snap):
    self._activation_refreshing = False
    try:
        self.root.after(0, self._apply_activation_state)
    except Exception:
        pass


def _gui_start_activation_verify(self):
    if getattr(self, '_activation_refreshing', False):
        return
    self._activation_refreshing = True
    self.activation_manager.verify_async(
        lambda snap: self.activation_queue.put(('verify', snap)))


def _gui_poll_activation_ui(self):
    if getattr(self, 'closing', False):
        return
    try:
        while True:
            kind, snap = self.activation_queue.get_nowait()
            if kind == 'verify':
                self._activation_refreshing = False
                if snap:
                    text = '激活状态：' + (snap.get('label') or '未激活')
                    if snap.get('message'):
                        text += '（' + str(snap.get('message')) + '）'
                    if text != getattr(self, '_last_activation_text', None):
                        self._last_activation_text = text
                        try:
                            self.append_event_now(text)
                        except Exception:
                            pass
                if snap and snap.get('verified') and getattr(self, '_startup_gated', True):
                    self._activation_success()
                else:
                    self._apply_activation_state()
    except queue.Empty:
        pass
    except Exception:
        pass
    try:
        self._activation_poll_id = self.root.after(150, self._poll_activation_ui)
    except Exception:
        pass


def _gui_reveal_main_window(self):
    if getattr(self, 'closing', False):
        return
    try:
        self.root.deiconify()
        self.root.update_idletasks()
        self.root.lift()
        self.root.focus_force()
        self._main_revealed = True
    except Exception:
        pass


def _gui_activation_success(self):
    """激活成功：关闭激活窗口，显示主界面并解锁全部功能。"""
    self._startup_gated = False
    win = getattr(self, 'activation_window', None)
    if win is not None:
        try:
            win.close()
        except Exception:
            self.activation_window = None
    self._apply_activation_state()
    self._reveal_main_window()
    try:
        self.append_event_now('激活成功，已进入主界面')
    except Exception:
        pass


def _gui_open_activation_window(self, startup_gate=False):
    if getattr(self, 'activation_window', None) is not None:
        try:
            self.activation_window.lift()
            self.activation_window.focus_set()
            self.activation_window._refresh_from_manager()
            return
        except Exception:
            self.activation_window = None
    self.activation_window = ActivationWindow(self, startup_gate=startup_gate)


def _gui_action_broadcast(self):
    if not self.activation_manager.feature_enabled(ACTIVATION_FEATURE_SCREEN):
        self.open_activation_window()
        return
    # 激活通过后仍沿用当前版本对“屏幕广播”的界面行为（协议尚未实现）。
    self.action_unsupported('屏幕广播')


TeacherGui._apply_activation_state = _gui_apply_activation_state
TeacherGui._start_activation_verify = _gui_start_activation_verify
TeacherGui._poll_activation_ui = _gui_poll_activation_ui
TeacherGui.open_activation_window = _gui_open_activation_window
TeacherGui.action_broadcast = _gui_action_broadcast
TeacherGui._reveal_main_window = _gui_reveal_main_window
TeacherGui._activation_success = _gui_activation_success


def main():
    demo = '--demo' in sys.argv[1:]
    try:
        root = tk.Tk()
    except Exception as e:
        sys.stderr.write('无法创建图形界面窗口（未安装 Tk 或没有可用显示环境）：%s\n' % e)
        raise SystemExit(1)
    _init_fonts(root)
    app = TeacherGui(root, demo=demo)
    try:
        root.mainloop()
    except KeyboardInterrupt:
        try:
            app.close()
        except Exception:
            pass


if __name__ == '__main__':
    main()
