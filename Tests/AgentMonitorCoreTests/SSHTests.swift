import Foundation
import Testing
@testable import AgentMonitorCore

struct SSHTests {
    @Test func destinationComesBeforeRemoteCommand() {
        #expect(SSHHosts.destination(arguments: ["ssh", "-vvp2222", "-o", "BatchMode=yes", "home", "work"]) == "home")
        #expect(SSHHosts.destination(arguments: ["ssh", "-T", "-D", "52823", "home", "bash"]) == "home")
        #expect(SSHHosts.destination(arguments: ["ssh", "--", "me@[2001:db8::1]"]) == "me@[2001:db8::1]")
        #expect(SSHHosts.destination(arguments: ["ssh", "-W", "host:22", "jump"]) == nil)
        #expect(SSHHosts.destination(arguments: ["ssh", "-Ocheck", "home"]) == nil)
        #expect(!SSHHosts.valid("home; whoami"))
        #expect(!SSHHosts.valid("home\n"))
    }

    @Test func registrationKeepsPatternAndIndependentToggles() {
        var settings = SSHHosts()
        settings.register("home")
        settings.register("me@192.0.2.4")
        let patterns = settings.hosts.map(\.dashPattern)
        #expect(patterns[0] != patterns[1])
        settings.hosts[0].enabled = false
        settings.enabled = false
        settings.register("home")
        #expect(settings.hosts.count == 2)
        #expect(settings.hosts.map(\.dashPattern) == patterns)
        #expect(settings.hosts[0].enabled)
        #expect(!settings.enabled)
    }

    @Test func remoteCardsUseHostAndLeafAndKeepSeparateIDs() throws {
        let local = Session(kind: .claude, pid: 42, cwd: "/home/alex/projects/monitor", started: 100)
        var remote = try JSONDecoder().decode(Session.self, from: JSONEncoder().encode(local))
        let host = SSHHost(destination: "alex@192.0.2.4", pattern: 1)
        remote.remote = RemoteSession(host: host, connectionPids: [1000])
        let card = CardModel(session: remote, now: 110)
        #expect(card.proj == "monitor")
        #expect(card.sshHost == "alex")
        #expect(card.dashPattern == host.dashPattern)
        #expect(local.id != remote.id)
        var other = remote
        other.remote = RemoteSession(host: SSHHost(destination: "work", pattern: 2), connectionPids: [1000])
        #expect(other.id != remote.id)
        #expect(CardModel(session: local, now: 110).dashPattern == nil)
    }
}
