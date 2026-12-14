import AgentMonitorCore
import Foundation
import os

/// SSH discovery and probe lifetime are serialized with the collector's background tick.
final class SSHMonitor {
    private struct Client {
        let pid: Int32
        let started: Double
        let destination: String
        let transport: String?
    }

    private let procs: SystemProcesses
    private let lock = NSLock()
    private var stopped = false
    private var probes: [String: Probe] = [:]
    private var attempts: [String: TimeInterval] = [:]

    init(procs: SystemProcesses) { self.procs = procs }

    func stop() {
        lock.lock()
        defer { lock.unlock() }
        stopped = true
        probes.values.forEach { $0.stop() }
        probes.removeAll()
    }

    func connectedHosts(_ hosts: [SSHHost]) -> Set<String> {
        Set(localClients(for: Set(hosts.map(\.destination))).map(\.destination))
    }

    func sessions() -> [Session] {
        lock.lock()
        defer { lock.unlock() }
        guard !stopped else { return [] }
        let settings = try? SSHHosts.load()
        let hosts = settings?.enabled == true ? settings?.hosts.filter(\.enabled) ?? [] : []
        let clients = hosts.isEmpty ? [] : localClients(for: Set(hosts.map(\.destination)))
        let byHost = Dictionary(grouping: clients, by: \.destination)

        for key in Array(probes.keys) where byHost[key] == nil {
            probes.removeValue(forKey: key)?.stop()
        }
        attempts = attempts.filter { byHost[$0.key] != nil }

        return hosts.flatMap { host -> [Session] in
            let key = host.destination
            guard let clients = byHost[key] else { return [] }
            let uptime = ProcessInfo.processInfo.systemUptime
            if let probe = probes[key], !probe.healthy(at: uptime) {
                probes.removeValue(forKey: key)?.stop()
            }
            if probes[key] == nil, uptime - (attempts[key] ?? -.infinity) >= 15 {
                attempts[key] = uptime
                probes[key] = Probe(host: key, uptime: uptime)
            }

            return (probes[key]?.snapshot() ?? []).compactMap { row in
                guard row.session.pid > 0 else { return nil }
                var session = row.session
                let transports = Set(row.connections)
                let ranked = clients.sorted {
                    let lhs = $0.transport.map(transports.contains) ?? false
                    let rhs = $1.transport.map(transports.contains) ?? false
                    return (lhs ? 1 : 0, $0.started, $0.pid) > (rhs ? 1 : 0, $1.started, $1.pid)
                }
                let matches = ranked.filter { $0.transport.map(transports.contains) ?? false }
                session.remote = RemoteSession(host: host, connectionPids: ranked.map(\.pid),
                                               exactPids: matches.map(\.pid))
                return session
            }
        }
    }

    private func localClients(for hosts: Set<String>) -> [Client] {
        var candidates: [(info: ProcInfo, host: String)] = []
        for pid in procs.allPids() {
            guard let info = procs.info(pid), info.name == "ssh" else { continue }
            let arguments = procs.arguments(pid)
            guard !arguments.contains(where: { $0.hasSuffix(" " + Probe.marker) }),
                  let host = SSHHosts.destination(arguments: arguments), hosts.contains(host)
            else { continue }
            candidates.append((info, host))
        }
        guard !candidates.isEmpty else { return [] }

        let ids = candidates.map { String($0.info.pid) }.joined(separator: ",")
        let tcp = Self.sockets(["-a", "-p", ids, "-iTCP", "-sTCP:ESTABLISHED"])
        let remaining = candidates.filter { tcp[$0.info.pid] == nil }.map { String($0.info.pid) }
        let unix = remaining.isEmpty ? [:] : Self.sockets(["-a", "-p", remaining.joined(separator: ","), "-U"])

        // ProxyJump and ProxyCommand can put the network socket on a child of the SSH client.
        var proxyOwners: [Int32: Int32] = [:]
        if !remaining.isEmpty {
            let parents = Set(remaining.compactMap { Int32($0) })
            for pid in procs.allPids() {
                var current = pid
                for _ in 0..<4 {
                    guard let parent = procs.info(current)?.ppid, parent > 1 else { break }
                    if parents.contains(parent) {
                        proxyOwners[pid] = parent
                        break
                    }
                    current = parent
                }
            }
        }
        let proxySockets = proxyOwners.isEmpty ? [:] : Self.sockets([
            "-a", "-p", proxyOwners.keys.sorted().map(String.init).joined(separator: ","),
            "-iTCP", "-sTCP:ESTABLISHED",
        ])
        let proxied = Set(proxySockets.keys.compactMap { proxyOwners[$0] })

        return candidates.compactMap { candidate in
            let pid = candidate.info.pid
            let transport = tcp[pid]?.lazy.compactMap(Self.transport).first
            // A multiplexed client has a connected Unix socket to its master and no TCP socket.
            guard transport != nil || proxied.contains(pid)
                    || unix[pid]?.contains(where: { $0.contains("->") }) == true else { return nil }
            return Client(pid: pid, started: candidate.info.started,
                          destination: candidate.host, transport: transport)
        }
    }

    private static func transport(_ socket: String) -> String? {
        let endpoints = socket.components(separatedBy: "->")
        guard endpoints.count == 2 else { return nil }
        let fields = endpoints.compactMap { endpoint -> String? in
            guard let colon = endpoint.lastIndex(of: ":") else { return nil }
            let address = endpoint[..<colon].trimmingCharacters(in: CharacterSet(charactersIn: "[]"))
            return "\(address) \(endpoint[endpoint.index(after: colon)...])"
        }
        return fields.count == 2 ? fields.joined(separator: " ") : nil
    }

    private static func sockets(_ arguments: [String]) -> [Int32: [String]] {
        let process = Process()
        let pipe = Pipe()
        process.executableURL = URL(fileURLWithPath: "/usr/sbin/lsof")
        process.arguments = ["-nP", "-w"] + arguments + ["-Fpn"]
        process.standardOutput = pipe
        process.standardError = FileHandle.nullDevice
        guard (try? process.run()) != nil else { return [:] }
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        var result: [Int32: [String]] = [:]
        var pid: Int32?
        for line in String(decoding: data, as: UTF8.self).split(separator: "\n") {
            if line.first == "p" { pid = Int32(line.dropFirst()) }
            if line.first == "n", let pid { result[pid, default: []].append(String(line.dropFirst())) }
        }
        return result
    }
}

private final class Probe {
    private static let logger = Logger(subsystem: "com.sjcsoftware.agent-monitor", category: "ssh")
    struct Row: Decodable {
        let session: Session
        let connections: [String]
    }

    static let marker = "agent-monitor-ssh-probe-v1"
    private static let prefix = Data("AGENT-MONITOR-SSH-1 ".utf8)
    private static let program = Bundle.module.url(forResource: "ssh-probe", withExtension: "py")
        .flatMap { try? Data(contentsOf: $0) }

    private let process = Process()
    private let pipe = Pipe()
    private let lock = NSLock()
    private let started: TimeInterval
    private var updated: TimeInterval?
    private var buffer = Data()
    private var rows: [Row] = []

    init?(host: String, uptime: TimeInterval) {
        guard let program = Self.program else { return nil }
        started = uptime
        process.executableURL = URL(fileURLWithPath: "/usr/bin/ssh")
        process.arguments = [
            "-T", "-oBatchMode=yes", "-oStrictHostKeyChecking=yes", "-oConnectTimeout=8",
            "-oServerAliveInterval=5", "-oServerAliveCountMax=2", "-oClearAllForwardings=yes",
            "-oControlMaster=no", "-oPermitLocalCommand=no", "-oRemoteCommand=none",
            "-oForwardAgent=no", "-oForwardX11=no", "-oForkAfterAuthentication=no",
            "--", host,
            "exec python3 -u -c 'import base64; exec(base64.b64decode(\"\(program.base64EncodedString())\"))' \(Self.marker)",
        ]
        process.standardInput = FileHandle.nullDevice
        process.standardOutput = pipe
        let errors = Pipe()
        process.standardError = errors
        errors.fileHandleForReading.readabilityHandler = { handle in
            let data = handle.availableData
            if data.isEmpty {
                handle.readabilityHandler = nil
            } else {
                let message = String(decoding: data.prefix(1000), as: UTF8.self)
                Self.logger.debug("SSH probe for \(host, privacy: .private): \(message, privacy: .private)")
            }
        }
        pipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            if data.isEmpty { handle.readabilityHandler = nil }
            else { self?.receive(data) }
        }
        do { try process.run() }
        catch {
            errors.fileHandleForReading.readabilityHandler = nil
            stop()
            return nil
        }
    }

    func stop() {
        pipe.fileHandleForReading.readabilityHandler = nil
        if process.isRunning { process.terminate() }
    }

    func healthy(at now: TimeInterval) -> Bool {
        lock.lock()
        defer { lock.unlock() }
        return process.isRunning && now - (updated ?? started) < (updated == nil ? 18 : 8)
    }

    func snapshot() -> [Row] {
        lock.lock()
        defer { lock.unlock() }
        return rows
    }

    private func receive(_ data: Data) {
        lock.lock()
        defer { lock.unlock() }
        buffer.append(data)
        while let newline = buffer.firstIndex(of: 10) {
            let line = buffer[..<newline]
            if line.starts(with: Self.prefix),
               let snapshot = try? JSONDecoder().decode([Row].self, from: line.dropFirst(Self.prefix.count)) {
                rows = snapshot
                updated = ProcessInfo.processInfo.systemUptime
            }
            buffer.removeSubrange(...newline)
        }
        if buffer.count > 2_000_000 { buffer.removeAll() }
    }
}
