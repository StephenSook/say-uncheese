//! Policy effects of successful writes in openshell-server/src/grpc.
//! Fixtures have a single sandbox, no global override and no implicit
//! providers. Optional reads describe the stored draft or attached profile.
use crate::{Result, wire};
use openshell_core::proto::SandboxPolicy;
use openshell_policy::{
    PolicyMergeOp as Op, ProviderPolicyLayer, compose_effective_policy, merge_policy,
    policy_covers_rule, provider_rule_name, validate_and_canonicalize_sandbox_policy,
};
use serde_json::{Value, json};

fn name<'a>(value: &'a Value, field: &str) -> Result<&'a str> {
    value[field]
        .as_str()
        .filter(|s| !s.is_empty())
        .ok_or_else(|| format!("missing {field}"))
}

fn merge(base: SandboxPolicy, operations: &[Op]) -> Result<SandboxPolicy> {
    merge_policy(base, operations)
        .map(|m| m.policy)
        .map_err(|e| e.to_string())
}

fn update(base: SandboxPolicy, req: &Value) -> Result<SandboxPolicy> {
    if req.get("settingKey").is_some() || req.get("deleteSetting").is_some() {
        return Err("settings need the gateway configuration".into());
    }
    match (req.get("policy"), req.get("mergeOperations")) {
        (Some(policy), None) => wire::policy(policy),
        (None, Some(ops))
            if req["global"] != true && ops.as_array().is_some_and(|a| !a.is_empty()) =>
        {
            merge(base, &wire::operations(ops)?)
        }
        _ => Err("need one policy replacement or sandbox merge".into()),
    }
}

// policy.rs: merge_chunk_into_policy_with_validation, stage_validated_merge_operation
// and remove_chunk_from_policy. Never trust the supplied candidate as the answer.
fn draft(
    mut base: SandboxPolicy,
    method: &str,
    req: &Value,
    reads: &Value,
) -> Result<SandboxPolicy> {
    let chunks = reads["draft"]["chunks"]
        .as_array()
        .ok_or("missing stored draft")?;
    let refs = if method == "ApproveAllDraftChunks" {
        req["approvals"]
            .as_array()
            .filter(|a| !a.is_empty())
            .ok_or("missing selected approvals")?
            .as_slice()
    } else {
        std::slice::from_ref(req)
    };
    for selection in refs {
        let id = name(selection, "chunkId")?;
        let chunk = chunks
            .iter()
            .find(|c| c["id"] == id)
            .ok_or("missing selected chunk")?;
        let rule_name = name(chunk, "ruleName")?.to_owned();
        if method == "UndoDraftChunk" && chunk["status"] == "approved" {
            base = merge(
                base,
                &[Op::RemoveBinary {
                    rule_name,
                    binary_path: name(chunk, "binary")?.into(),
                }],
            )?;
        } else if method != "UndoDraftChunk"
            && chunk["status"] == "pending"
            && name(selection, "reviewToken")? == name(chunk, "reviewToken")?
        {
            let rule = wire::rule(&chunk["proposedRule"])?;
            base = merge(
                base,
                &[Op::AddRule {
                    rule_name,
                    rule: rule.clone(),
                }],
            )?;
            if !policy_covers_rule(&base, &rule) {
                return Err("merged draft coverage could not be confirmed".into());
            }
        } else {
            return Err("need the reviewed draft revision and status".into());
        }
    }
    Ok(base)
}

// policy.rs: provider_policy_context_from_records. Only an already resolved
// credential-free profile with explicit endpoint and binary data is supported.
fn attach(base: SandboxPolicy, req: &Value, reads: &Value) -> Result<SandboxPolicy> {
    let provider = &reads["provider"];
    let profile = &reads["profile"];
    let instance = name(req, "provider")?;
    let workspace = name(&req["workspaceScope"], "workspace")?;
    if name(&provider["metadata"], "name")? != instance
        || name(provider, "type")? != name(profile, "id")?
        || provider.get("config").is_some()
        || profile.get("credentials").is_some()
        || provider["profileWorkspace"] != workspace
        || provider["metadata"]["workspace"] != workspace
        || profile["scope"] != "workspace"
    {
        return Err("need a resolved workspace provider and active profile".into());
    }
    let rule_name = provider_rule_name(instance);
    let rule = wire::rule(&json!({
        "name":rule_name, "endpoints":profile["endpoints"], "binaries":profile["binaries"]
    }))?;
    Ok(compose_effective_policy(
        &base,
        &[ProviderPolicyLayer { rule_name, rule }],
    ))
}

pub fn after_write(case: &Value) -> Result<SandboxPolicy> {
    let base = wire::policy(&case["current_policy"])?;
    let method = name(&case["write"], "method")?;
    let req = &case["write"]["request"];
    let reads = &case["reads"];
    if req.as_object().is_none_or(|r| r.is_empty()) {
        return Err("missing request".into());
    }
    let policy = match method {
        "UpdateConfig" => update(base, req)?,
        "CreateSandbox"
            if req.get("workloadTemplate").is_none() && req["spec"].get("providers").is_none() =>
        {
            wire::policy(&req["spec"]["policy"])?
        }
        "CreateSandbox" => return Err("need resolved template or provider layers".into()),
        // sandbox.rs: reactivation uses the existing effective policy.
        "StartSandbox" | "ResumeSandbox" => {
            name(req, "name")?;
            base
        }
        "UpdateSandbox"
            if (req.get("labels").is_some() || req.get("annotations").is_some())
                && ["command", "environment", "image"]
                    .iter()
                    .all(|k| req.get(k).is_none()) =>
        {
            base
        }
        "UpdateSandbox" => return Err("need pending workload state".into()),
        // Editing a pending proposal does not commit it.
        "EditDraftChunk" => {
            name(req, "chunkId")?;
            wire::rule(&req["proposedRule"])?;
            base
        }
        "ApproveDraftChunk" | "ApproveAllDraftChunks" | "UndoDraftChunk" => {
            draft(base, method, req, reads)?
        }
        "SubmitPolicyAnalysis" => {
            return Err("need auto-approval settings and prover result".into());
        }
        "AttachSandboxProvider" => attach(base, req, reads)?,
        "ImportProviderProfiles" | "UpdateProviderProfiles" => {
            return Err("need profile catalog and sandbox attachments".into());
        }
        "CreateProvider" | "UpdateProvider" => {
            return Err("need provider resolution and sandbox attachments".into());
        }
        "ConfigureProviderRefresh" | "RotateProviderCredential" | "DeleteProviderRefresh" => {
            return Err("need provider refresh state and attached profile".into());
        }
        _ => return Err("unmapped write method".into()),
    };
    validate_and_canonicalize_sandbox_policy(policy).map_err(|e| e.to_string())
}
