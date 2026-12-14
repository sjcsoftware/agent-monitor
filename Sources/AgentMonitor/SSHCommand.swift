import AgentMonitorCore
import Foundation

extension Commands {
    static func ssh(_ args: [String]) -> Int32 {
        do {
            switch args.first {
            case "list" where args.count == 1:
                let settings = try SSHHosts.load()
                print("SSH monitoring: \(settings.enabled ? "on" : "off")")
                let active = SSHMonitor(procs: SystemProcesses()).connectedHosts(settings.hosts)
                for host in settings.hosts {
                    print("  \(host.destination)  \(host.enabled ? "on" : "off")  \(active.contains(host.destination) ? "connected" : "disconnected")")
                }
                return 0
            case "on", "off":
                let enabled = args[0] == "on"
                if args.count == 1 {
                    try SSHHosts.edit { $0.enabled = enabled }
                    print("SSH monitoring: \(args[0])")
                    return 0
                }
                if args.count == 2, args[1].hasPrefix("--") {
                    let destination = String(args[1].dropFirst(2))
                    try SSHHosts.edit { settings in
                        guard let index = settings.hosts.firstIndex(where: { $0.destination == destination }) else {
                            throw UnknownHost(destination: destination)
                        }
                        settings.hosts[index].enabled = enabled
                    }
                    print("\(destination): \(args[0])")
                    return 0
                }
            case let destination? where args.count == 1 && SSHHosts.valid(destination):
                try SSHHosts.edit { $0.register(destination) }
                print("Registered \(destination). Monitoring starts when you connect to it with SSH.")
                return 0
            default:
                break
            }
            fputs("usage: agent-monitor ssh <destination|list|on|off> [--destination for on/off]\n", stderr)
            return 2
        } catch {
            fputs("agent-monitor ssh: \(error)\n", stderr)
            return 1
        }
    }

    private struct UnknownHost: Error, CustomStringConvertible {
        let destination: String
        var description: String { "unknown host \(destination)" }
    }
}
