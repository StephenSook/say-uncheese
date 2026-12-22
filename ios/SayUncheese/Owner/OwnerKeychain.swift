import Foundation
import Security

@MainActor
protocol OwnerTokenStore {
    func read() -> String?
    func save(_ token: String) -> Bool
    func remove() -> Bool
}

struct OwnerKeychain: OwnerTokenStore {
    let origin: URL

    var query: [String: Any] {
        [kSecClass as String: kSecClassGenericPassword,
         kSecAttrService as String: "app.sayuncheese.ios.owner",
         kSecAttrAccount as String: origin.absoluteString,
         kSecAttrSynchronizable as String: false]
    }

    var attributes: [String: Any] {
        [kSecAttrAccessible as String: kSecAttrAccessibleWhenUnlockedThisDeviceOnly]
    }

    func read() -> String? {
        var lookup = query
        lookup[kSecReturnData as String] = true
        var result: CFTypeRef?
        guard SecItemCopyMatching(lookup as CFDictionary, &result) == errSecSuccess,
              let data = result as? Data else { return nil }
        return String(data: data, encoding: .utf8)
    }

    func save(_ token: String) -> Bool {
        var values = attributes
        values[kSecValueData as String] = Data(token.utf8)
        let status = SecItemUpdate(query as CFDictionary, values as CFDictionary)
        guard status == errSecItemNotFound else { return status == errSecSuccess }
        let item = query.merging(values) { _, new in new }
        return SecItemAdd(item as CFDictionary, nil) == errSecSuccess
    }

    func remove() -> Bool {
        let status = SecItemDelete(query as CFDictionary)
        return status == errSecSuccess || status == errSecItemNotFound
    }
}
