import Foundation

public struct SSHHost: Codable, Equatable, Sendable {
    public let destination: String
    public let pattern: Int
    public var enabled = true

    public var name: String { destination.components(separatedBy: "@").first ?? destination }

    public var dashPattern: [Double] {
        let styles: [[Double]] = [[1, 2], [4, 2], [2, 3], [5, 2, 1, 2], [1, 2, 1, 4], [7, 3]]
        let index = max(0, pattern)
        if index < styles.count { return styles[index] }
        return [Double(2 + index % 5), 2, 1, Double(3 + index / 5)]
    }
}

public struct SSHHosts: Codable, Equatable {
    public var enabled = true
    public var hosts: [SSHHost] = []

    private static var file: URL {
        URL(fileURLWithPath: Paths.home).appendingPathComponent("Library/Application Support/AgentMonitor/ssh.json")
    }

    public static func load() throws -> Self {
        do {
            return try JSONDecoder().decode(Self.self, from: Data(contentsOf: file))
        } catch let error as NSError where error.domain == NSCocoaErrorDomain && error.code == NSFileReadNoSuchFileError {
            return Self()
        }
    }

    public static func edit(_ update: (inout Self) throws -> Void) throws {
        let dir = file.deletingLastPathComponent()
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let fd = open(dir.appendingPathComponent("ssh.lock").path, O_CREAT | O_RDWR, 0o600)
        guard fd >= 0 else { throw POSIXError(POSIXErrorCode(rawValue: errno) ?? .EIO) }
        defer { close(fd) }
        guard flock(fd, LOCK_EX) == 0 else { throw POSIXError(POSIXErrorCode(rawValue: errno) ?? .EIO) }
        var settings = try load()
        try update(&settings)
        try JSONEncoder().encode(settings).write(to: file, options: .atomic)
    }

    public mutating func register(_ destination: String) {
        if let index = hosts.firstIndex(where: { $0.destination == destination }) {
            hosts[index].enabled = true
        } else {
            hosts.append(SSHHost(destination: destination, pattern: hosts.count))
        }
    }

    public static func valid(_ destination: String) -> Bool {
        destination.range(of: #"^[A-Za-z0-9_][A-Za-z0-9_.:-]*(?:@[A-Za-z0-9_\[][A-Za-z0-9_.:\]-]*)?\z"#,
                          options: .regularExpression) != nil
    }

    /// Extract the destination from the actual argv, before any remote command.
    public static func destination(arguments: [String]) -> String? {
        let optionsWithValue = "BbcDEeFIiJLlmOoPpRSw"
        var needsValue = false
        var endOfOptions = false
        for arg in arguments.dropFirst() {
            if needsValue {
                needsValue = false
                continue
            }
            if arg == "--", !endOfOptions {
                endOfOptions = true
                continue
            }
            if arg.hasPrefix("-"), !endOfOptions {
                let flags = arg.dropFirst()
                for index in flags.indices {
                    let flag = flags[index]
                    if "fGOVWQ".contains(flag) { return nil }
                    if optionsWithValue.contains(flag) {
                        needsValue = index == flags.indices.last
                        break
                    }
                }
                continue
            }
            return valid(arg) ? arg : nil
        }
        return nil
    }
}

public struct RemoteSession: Equatable, Sendable {
    public let host: SSHHost
    public let connectionPids: [Int32]
    public let exactPids: [Int32]

    public init(host: SSHHost, connectionPids: [Int32], exactPids: [Int32] = []) {
        self.host = host
        self.connectionPids = connectionPids
        self.exactPids = exactPids
    }
}
