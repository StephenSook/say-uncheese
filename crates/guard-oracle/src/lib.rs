//! Evaluate one proposed policy change without contacting a gateway.
mod policy;
mod wire;

use openshell_core::{endpoint_path, proto::SandboxPolicy};
use openshell_policy_runtime_interface::L7PolicyContext;
use openshell_supervisor_network::{
    l7::{EnforcementMode, L7Protocol, L7RequestInfo, TlsMode, parse_l7_config},
    opa::{NetworkInput, OpaEngine},
};
use serde::Deserialize;
use serde_json::{Value, json};
use std::collections::BTreeSet;

type Result<T> = std::result::Result<T, String>;

#[derive(Deserialize)]
struct Withdrawal {
    host: String,
    port: u16,
    path: String,
    binaries: Vec<String>,
}

fn probes(policy: &SandboxPolicy, withdrawn: &Withdrawal) -> Result<BTreeSet<String>> {
    if !withdrawn.binaries.is_empty() {
        return Ok(withdrawn.binaries.iter().cloned().collect());
    }
    let mut paths = BTreeSet::new();
    for binary in policy.network_policies.values().flat_map(|r| &r.binaries) {
        let pattern = &binary.path;
        if pattern.contains(['[', ']', '{', '}', '?', '\\']) {
            return Err("cannot construct a concrete binary for this pattern".into());
        }
        // Exercise literal names and a concrete member of each star glob.
        paths.insert(pattern.replace("**", "probe").replace('*', "x"));
    }
    let mut other = "/opt/guard-oracle/unlisted".to_owned();
    while paths.contains(&other) {
        other.push('x');
    }
    paths.insert(other);
    Ok(paths)
}

fn allowed(engine: &OpaEngine, w: &Withdrawal, binary: &str, method: &str) -> Result<bool> {
    let input = NetworkInput {
        host: w.host.clone(),
        port: w.port,
        binary_path: binary.into(),
        binary_sha256: String::new(),
        ancestors: vec![],
        cmdline_paths: vec![],
    };
    let connection = engine.evaluate_network(&input).map_err(|e| e.to_string())?;
    if !connection.allowed {
        return Ok(false);
    }
    // evaluate_network checks CONNECT only. Follow the proxy into the REST
    // tunnel for an inspected route, including its audit-only default.
    let (configs, generation) = engine
        .query_endpoint_configs_with_generation(&input)
        .map_err(|e| e.to_string())?;
    let routes: Vec<_> = configs.iter().filter_map(parse_l7_config).collect();
    if routes.is_empty() {
        return Ok(true);
    }
    let Some(route) = endpoint_path::select_most_specific(&routes, &w.path, |c| &c.path) else {
        return Ok(false);
    };
    if route.protocol != L7Protocol::Rest || route.tls == TlsMode::Skip {
        return Err("requires a different tunnel protocol".into());
    }
    let tunnel = engine
        .clone_engine_for_tunnel(generation)
        .map_err(|e| e.to_string())?;
    let ctx = L7PolicyContext {
        host: w.host.clone(),
        port: w.port,
        binary_path: binary.into(),
        policy_name: connection.matched_policy.unwrap_or_default(),
        ancestors: vec![],
        cmdline_paths: vec![],
    };
    let request = L7RequestInfo {
        action: method.into(),
        target: w.path.clone(),
        query_params: Default::default(),
        graphql: None,
        jsonrpc: None,
    };
    let decision = tunnel
        .evaluate_request(&ctx, &request)
        .map_err(|e| e.to_string())?;
    Ok(decision.allowed || route.enforcement == EnforcementMode::Audit)
}

fn evaluate(case: &Value) -> Result<(&'static str, String)> {
    let policy = policy::after_write(case)?;
    let w: Withdrawal = wire::read(&case["withdrawn"])?;
    if w.host.is_empty() || w.port == 0 || !w.path.starts_with('/') {
        return Err("incomplete withdrawal".into());
    }
    let engine = OpaEngine::from_proto(&policy).map_err(|e| e.to_string())?;
    let mut granted = vec![];
    let mut failure = None;
    let paths = probes(&policy, &w)?;
    for path in &paths {
        match allowed(&engine, &w, path, "GET") {
            Ok(true) => granted.push(path.as_str()),
            Ok(false) => (),
            Err(error) => failure = Some(error),
        }
    }
    if !granted.is_empty() {
        Ok((
            "allows_withdrawn",
            format!("GET allowed for {}", granted.join(", ")),
        ))
    } else if let Some(error) = failure {
        Err(error)
    } else {
        Ok((
            "denies_withdrawn",
            format!("GET denied for {} binary probes", paths.len()),
        ))
    }
}

pub fn check(case: &Value) -> Value {
    let (result, detail) = evaluate(case).unwrap_or_else(|error| ("cannot_check", error));
    json!({"id":case["id"],"result":result,"detail":detail})
}

#[cfg(test)]
mod tests;
