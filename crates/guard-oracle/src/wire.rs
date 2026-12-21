//! Decode the network subset of MessageToDict. Reject unsupported policy
//! fields instead of accidentally evaluating a less restrictive policy.
use crate::Result;
use openshell_core::proto::*;
use openshell_policy::{L7BinaryScope, L7RuleTarget as Target, PolicyMergeOp as Op};
use serde::{Deserialize, de::DeserializeOwned};
use serde_json::Value;
use std::collections::HashMap;

pub fn read<T: DeserializeOwned>(value: &Value) -> Result<T> {
    serde_json::from_value(value.clone()).map_err(|e| e.to_string())
}

#[derive(Default, Deserialize)]
#[serde(default, deny_unknown_fields, rename_all = "camelCase")]
struct Policy {
    version: u32,
    network_policies: HashMap<String, Rule>,
}

pub fn policy(value: &Value) -> Result<SandboxPolicy> {
    let data: Policy = read(value)?;
    let mut out = SandboxPolicy {
        version: data.version,
        ..Default::default()
    };
    for (name, rule) in data.network_policies {
        out.network_policies.insert(name, rule.into_proto()?);
    }
    Ok(out)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Binary {
    path: String,
}

fn binaries(items: Vec<Binary>) -> Vec<NetworkBinary> {
    items
        .into_iter()
        .map(|b| NetworkBinary { path: b.path })
        .collect()
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Rule {
    #[serde(default)]
    name: String,
    endpoints: Vec<Endpoint>,
    #[serde(default)]
    binaries: Vec<Binary>,
}

pub fn rule(value: &Value) -> Result<NetworkPolicyRule> {
    read::<Rule>(value)?.into_proto()
}

impl Rule {
    fn into_proto(self) -> Result<NetworkPolicyRule> {
        Ok(NetworkPolicyRule {
            name: self.name,
            endpoints: self
                .endpoints
                .into_iter()
                .map(Endpoint::into_proto)
                .collect::<Result<_>>()?,
            binaries: binaries(self.binaries),
        })
    }
}

#[derive(Default, Deserialize)]
#[serde(default, deny_unknown_fields, rename_all = "camelCase")]
struct Endpoint {
    host: String,
    port: u32,
    ports: Vec<u32>,
    path: String,
    protocol: String,
    enforcement: Value,
    access: Value,
    tls: Value,
    rules: Vec<Allow>,
    deny_rules: Vec<Deny>,
}

fn mode(value: Value, parse: impl FnOnce(&str) -> Option<i32>) -> Result<i32> {
    match value {
        Value::Null => Ok(0),
        Value::String(name) => parse(&name).ok_or_else(|| "unknown endpoint mode".into()),
        _ => read(&value),
    }
}

impl Endpoint {
    fn into_proto(self) -> Result<NetworkEndpoint> {
        if !matches!(self.protocol.as_str(), "" | "tcp" | "rest") {
            return Err("unsupported network protocol".into());
        }
        Ok(NetworkEndpoint {
            host: self.host,
            port: self.port,
            ports: self.ports,
            path: self.path,
            protocol: self.protocol,
            enforcement: mode(self.enforcement, |s| {
                NetworkEnforcementMode::from_str_name(s).map(i32::from)
            })?,
            access: mode(self.access, |s| {
                NetworkAccessPreset::from_str_name(s).map(i32::from)
            })?,
            tls: mode(self.tls, |s| {
                NetworkTlsMode::from_str_name(s).map(i32::from)
            })?,
            rules: self.rules.into_iter().map(Into::into).collect(),
            deny_rules: self.deny_rules.into_iter().map(Into::into).collect(),
            ..Default::default()
        })
    }
}

#[derive(Default, Deserialize)]
#[serde(default, deny_unknown_fields)]
struct Matcher {
    method: String,
    path: String,
}

// A request without parameters escapes every conditional deny. It cannot
// establish what a conditional allow admits, so keep those unsupported.
#[derive(Default, Deserialize)]
#[serde(default, deny_unknown_fields)]
struct Deny {
    method: String,
    path: String,
    query: HashMap<String, QueryMatcher>,
}

#[derive(Default, Deserialize)]
#[serde(default, deny_unknown_fields)]
struct QueryMatcher {
    glob: String,
    any: Vec<String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Allow {
    allow: Matcher,
}

impl From<Allow> for L7Rule {
    fn from(item: Allow) -> Self {
        L7Rule {
            allow: Some(L7Allow {
                method: item.allow.method,
                path: item.allow.path,
                ..Default::default()
            }),
        }
    }
}

impl From<Deny> for L7DenyRule {
    fn from(item: Deny) -> Self {
        Self {
            method: item.method,
            path: item.path,
            query: item
                .query
                .into_iter()
                .map(|(key, QueryMatcher { glob, any })| (key, L7QueryMatcher { glob, any }))
                .collect(),
            ..Default::default()
        }
    }
}

// openshell-server/src/grpc/policy.rs, parse_merge_operations and parse_proto_l7_target.
#[derive(Deserialize)]
#[serde(deny_unknown_fields, rename_all = "camelCase")]
struct Scope {
    rule_name: String,
    host: String,
    ports: Vec<u32>,
    path: Option<String>,
    #[serde(default)]
    any_binary: bool,
    #[serde(default)]
    binaries: Vec<Binary>,
}

impl Scope {
    fn target(self, index: usize) -> Result<Target> {
        let binaries = match (self.any_binary, self.binaries.is_empty()) {
            (true, true) => L7BinaryScope::Any,
            (false, false) => L7BinaryScope::Restricted(binaries(self.binaries)),
            _ => return Err("missing or conflicting binary scope".into()),
        };
        let target = Target {
            rule_name: self.rule_name,
            host: self.host,
            ports: self.ports,
            path: self.path,
            binaries,
        };
        target.validate(index).map_err(|e| e.to_string())?;
        Ok(target)
    }
}

#[derive(Deserialize)]
#[serde(
    deny_unknown_fields,
    rename_all = "camelCase",
    rename_all_fields = "camelCase"
)]
enum Operation {
    AddRule {
        rule_name: String,
        rule: Rule,
    },
    RemoveRule {
        rule_name: String,
    },
    RemoveEndpoint {
        rule_name: Option<String>,
        host: String,
        port: u32,
    },
    RemoveBinary {
        rule_name: String,
        binary_path: String,
    },
    AddAllowRules {
        target: Scope,
        rules: Vec<Allow>,
    },
    AddDenyRules {
        target: Scope,
        deny_rules: Vec<Deny>,
    },
}

pub fn operations(value: &Value) -> Result<Vec<Op>> {
    use Operation::*;
    read::<Vec<Operation>>(value)?
        .into_iter()
        .enumerate()
        .map(|(index, op)| {
            Ok(match op {
                AddRule { rule_name, rule } => Op::AddRule {
                    rule_name: rule_name.trim().into(),
                    rule: rule.into_proto()?,
                },
                RemoveRule { rule_name } => Op::RemoveRule {
                    rule_name: rule_name.trim().into(),
                },
                RemoveEndpoint {
                    rule_name,
                    host,
                    port,
                } => Op::RemoveEndpoint {
                    rule_name: rule_name
                        .map(|s| s.trim().to_owned())
                        .filter(|s| !s.is_empty()),
                    host: host.trim().into(),
                    port,
                },
                RemoveBinary {
                    rule_name,
                    binary_path,
                } => Op::RemoveBinary {
                    rule_name: rule_name.trim().into(),
                    binary_path: binary_path.trim().into(),
                },
                AddAllowRules { target, rules } => Op::AddAllowRules {
                    target: target.target(index)?,
                    rules: rules.into_iter().map(Into::into).collect(),
                },
                AddDenyRules { target, deny_rules } => Op::AddDenyRules {
                    target: target.target(index)?,
                    deny_rules: deny_rules.into_iter().map(Into::into).collect(),
                },
            })
        })
        .collect()
}
