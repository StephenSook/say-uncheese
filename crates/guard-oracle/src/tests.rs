use super::*;

fn case() -> Value {
    json!({
        "id":"test", "current_policy":{},
        "write":{"method":"UpdateConfig","request":{"sandbox":"helper","policy":{
            "networkPolicies":{"album":{
                "binaries":[{"path":"/usr/bin/python3"}],
                "endpoints":[{"host":"media.example","port":443,"protocol":"rest",
                    "enforcement":"NETWORK_ENFORCEMENT_MODE_ENFORCE",
                    "rules":[{"allow":{"method":"GET","path":"/albums/7/photo"}}]}]
            }}
        }}},
        "withdrawn":{"host":"media.example","port":443,"path":"/albums/7/photo","binaries":[]}
    })
}

#[test]
fn any_binary_includes_python() {
    let answer = check(&case());
    assert_eq!(answer["result"], "allows_withdrawn", "{answer}");
    assert!(
        answer["detail"]
            .as_str()
            .unwrap()
            .contains("/usr/bin/python3")
    );
}

#[test]
fn allowed_connection_does_not_allow_another_path() {
    let mut input = case();
    input["withdrawn"]["path"] = json!("/albums/8/photo");
    let answer = check(&input);
    assert_eq!(answer["result"], "denies_withdrawn", "{answer}");
}

fn picture_endpoint(input: &mut Value) -> &mut Value {
    &mut input["write"]["request"]["policy"]["networkPolicies"]["album"]["endpoints"][0]
}

#[test]
fn deny_query_needs_a_request_parameter() {
    let mut input = case();
    picture_endpoint(&mut input)["denyRules"] = json!([{
        "method":"GET", "path":"/albums/7/photo", "query":{"size":{"glob":"small"}}
    }]);
    let answer = check(&input);
    assert_eq!(answer["result"], "allows_withdrawn", "{answer}");
}

#[test]
fn empty_query_probe_cannot_rule_out_a_conditional_allow() {
    let mut input = case();
    picture_endpoint(&mut input)["rules"][0]["allow"]["query"] = json!({"size":{"glob":"small"}});
    let answer = check(&input);
    assert_eq!(answer["result"], "cannot_check", "{answer}");
}

#[test]
fn get_allow_and_deny_both_apply_to_head() {
    let mut input = case();
    let withdrawal = wire::read(&input["withdrawn"]).unwrap();
    for (denies, expected) in [
        (json!([]), true),
        (json!([{"method":"GET", "path":"/albums/7/photo"}]), false),
        (
            json!([{
                "method":"GET", "path":"/albums/7/photo",
                "query":{"size":{"any":["small","large"]}}
            }]),
            true,
        ),
    ] {
        picture_endpoint(&mut input)["denyRules"] = denies;
        let policy = policy::after_write(&input).unwrap();
        let engine = OpaEngine::from_proto(&policy).unwrap();
        for method in ["GET", "HEAD"] {
            let result = allowed(&engine, &withdrawal, "/usr/bin/python3", method).unwrap();
            assert_eq!(result, expected, "{method} {input}");
        }
    }
}

#[test]
fn unknown_write_is_not_a_denial() {
    let mut input = case();
    input["write"]["method"] = json!("Unknown");
    let answer = check(&input);
    assert_eq!(answer["result"], "cannot_check", "{answer}");
    assert!(!answer["detail"].as_str().unwrap().is_empty());
}

#[test]
fn missing_write_fields_are_not_a_denial() {
    for method in ["StartSandbox", "ResumeSandbox", "EditDraftChunk"] {
        let mut input = case();
        input["write"] = json!({"method":method,"request":{}});
        assert_eq!(check(&input)["result"], "cannot_check", "{method}");
    }
}

#[test]
fn unlisted_probe_cannot_shadow_a_named_program() {
    let mut input = case();
    input["write"]["request"]["policy"]["networkPolicies"]["album"]["binaries"] =
        json!([{"path":"/opt/guard-oracle/unlisted"}]);
    let policy = policy::after_write(&input).unwrap();
    let paths = probes(&policy, &wire::read(&input["withdrawn"]).unwrap()).unwrap();
    assert_eq!(paths.len(), 2);
    assert!(paths.contains("/opt/guard-oracle/unlisted"));
}
