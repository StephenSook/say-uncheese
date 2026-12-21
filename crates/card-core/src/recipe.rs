//! Only the parser can construct a recipe. Keep the JSON type checks before
//! conversion, including the distinction between an integer and a float.
use super::Error;
use serde::de::{self, Deserialize, MapAccess, Visitor};
use serde_json::value::RawValue;
use std::{collections::BTreeMap, fmt};

#[derive(Debug, PartialEq, Eq)]
pub struct Recipe {
    pub(crate) template: String,
    pub(crate) greeting: String,
    pub(crate) offset: i32,
    pub(crate) text_size: i32,
    pub(crate) fallback: String,
    pub(crate) photo: Option<String>,
}

struct Object<'a>(BTreeMap<String, &'a RawValue>);
impl<'a> Deserialize<'a> for Object<'a> {
    fn deserialize<D: de::Deserializer<'a>>(d: D) -> Result<Self, D::Error> {
        struct Fields;
        impl<'a> Visitor<'a> for Fields {
            type Value = Object<'a>;
            fn expecting(&self, f: &mut fmt::Formatter) -> fmt::Result {
                f.write_str("an object")
            }
            fn visit_map<M: MapAccess<'a>>(self, mut map: M) -> Result<Self::Value, M::Error> {
                let mut fields = BTreeMap::new();
                while let Some((k, v)) = map.next_entry()? {
                    if fields.insert(k, v).is_some() {
                        return Err(de::Error::custom("duplicate JSON field"));
                    }
                }
                Ok(Object(fields))
            }
        }
        d.deserialize_map(Fields)
    }
}

impl<'a> Object<'a> {
    fn parse(raw: &'a str) -> Result<Self, Error> {
        serde_json::from_str(raw).map_err(|_| Error("invalid object or duplicate JSON field"))
    }
    fn get(&self, key: &str) -> Result<&'a str, Error> {
        self.0
            .get(key)
            .map(|v| v.get())
            .ok_or(Error("missing field"))
    }
    fn string(&self, key: &str) -> Result<String, Error> {
        serde_json::from_str(self.get(key)?).map_err(|_| Error("expected a string"))
    }
    fn number(&self, key: &str, min: i32, max: i32) -> Result<i32, Error> {
        self.get(key)?
            .parse()
            .ok()
            .filter(|n| (min..=max).contains(n))
            .ok_or(Error("invalid layout integer"))
    }
}

const BUNDLES: [(&str, &str); 5] = [
    (
        "globe-v1",
        include_str!("../../../services/renderer_py/recipes/globe.json"),
    ),
    (
        "foil-v1",
        include_str!("../../../services/renderer_py/recipes/foil.json"),
    ),
    (
        "post-v1",
        include_str!("../../../services/renderer_py/recipes/post.json"),
    ),
    (
        "envelope-v1",
        include_str!("../../../services/renderer_py/recipes/envelope.json"),
    ),
    (
        "tag-v1",
        include_str!("../../../services/renderer_py/recipes/tag.json"),
    ),
];

impl Recipe {
    pub fn bundled(name: &str) -> Result<Self, Error> {
        let (_, raw) = BUNDLES
            .iter()
            .find(|(n, _)| *n == name)
            .ok_or(Error("unknown template"))?;
        let recipe = Self::parse(raw)?;
        if recipe.template != name || recipe.photo.is_some() {
            return Err(Error("invalid bundled recipe"));
        }
        Ok(recipe)
    }
    pub fn size(&self) -> (u32, u32) {
        match self.template.as_str() {
            "tag-v1" => (750, 1050),
            "envelope-v1" => (1500, 1050),
            _ => (1500, 2100),
        }
    }
    pub fn is_clean(&self) -> bool {
        self.photo.is_none()
    }
    pub fn parse(raw: &str) -> Result<Self, Error> {
        let fields = Object::parse(raw)?;
        if fields.0.len() != 5 {
            return Err(Error("invalid recipe fields"));
        }
        let template = fields.string("template")?;
        let fallback = fields.string("fallback")?;
        if !BUNDLES.iter().any(|(t, _)| *t == template)
            || !matches!(fallback.as_str(), "village" | "alpine" | "fir")
        {
            return Err(Error("unknown template or fallback"));
        }
        let greeting = fields.string("greeting")?;
        if greeting.len() > 48
            || greeting.trim().is_empty()
            || !greeting.bytes().all(|c| (32..=126).contains(&c))
        {
            return Err(Error("use a short printable ASCII greeting"));
        }
        let layout = Object::parse(fields.get("layout")?)?;
        if layout.0.len() != 2 {
            return Err(Error("invalid layout"));
        }
        let offset = layout.number("offset", -40, 40)?;
        let text_size = layout.number("text_size", 40, 80)?;
        let assets = Object::parse(fields.get("assets")?)?;
        let photo = match assets.0.len() {
            0 => None,
            1 if matches!(template.as_str(), "globe-v1" | "foil-v1" | "post-v1") => {
                let hash = assets.string("photo")?;
                if hash.len() != 64
                    || !hash
                        .bytes()
                        .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
                {
                    return Err(Error("expected lowercase SHA-256"));
                }
                Some(hash)
            }
            _ => return Err(Error("unsupported asset")),
        };
        Ok(Self {
            template,
            greeting,
            offset,
            text_size,
            fallback,
            photo,
        })
    }
}
