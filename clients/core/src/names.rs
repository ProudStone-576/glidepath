//! Names of controls that must not be recorded: the brain's own rule
//! (`SENSITIVE_FIELD` in src/glidepath/safety/gate.py), here so that a
//! demonstration is filtered on the device, before anything is sent.
//!
//! The word lists are generated (tests/test_client_name_rules.py). A name
//! this module cannot read for sure (another script, decomposed or
//! compatibility letters, invisible characters) counts as private: Python
//! normalizes those first, and guessing here could let one through.

use std::collections::HashMap;
use std::sync::OnceLock;

struct Rules {
    stems: Vec<&'static str>,
    words: Vec<&'static str>,
    bare: HashMap<char, char>,
    like: HashMap<char, char>,
}

fn rules() -> &'static Rules {
    static RULES: OnceLock<Rules> = OnceLock::new();
    RULES.get_or_init(|| {
        let part = |name: &str| -> Vec<&'static str> {
            let head = format!("[{name}]");
            let lines = include_str!("names.txt").lines();
            let after = lines.skip_while(|l| *l != head).skip(1);
            after.take_while(|l| !l.starts_with('[')).collect()
        };
        let pairs = |name: &str| {
            part(name)
                .into_iter()
                .filter_map(|l| l.split_once(' '))
                .filter_map(|(a, b)| Some((a.chars().next()?, b.chars().next()?)))
                .collect()
        };
        Rules {
            stems: part("stems"),
            words: part("words"),
            bare: pairs("bare"),
            like: pairs("like"),
        }
    })
}

/// Letters whose composed form is all there is to read, in the scripts the
/// word lists cover, and the marks and symbols controls are labelled with.
fn readable(c: char) -> bool {
    let rules = rules();
    matches!(c,
        ' '..='~'
        | '\u{a0}'..='\u{bf}' | '\u{2010}'..='\u{2027}' | '\u{2030}'..='\u{205e}' | '\u{20a0}'..='\u{20bf}'
        | '\u{2190}'..='\u{23ff}' | '\u{2500}'..='\u{27bf}' | '\u{2900}'..='\u{2bff}' | '\u{3000}'..='\u{3030}'
        | '\u{1f300}'..='\u{1faff}'
        | '\u{621}'..='\u{63a}' | '\u{641}'..='\u{64a}' | '\u{671}'..='\u{674}' | '\u{679}'..='\u{6d3}' // Arabic
        | '\u{901}'..='\u{957}' | '\u{960}'..='\u{97f}' // Devanagari
        | '\u{3041}'..='\u{3096}' | '\u{30a1}'..='\u{30ff}' // kana
        | '\u{3400}'..='\u{4dbf}' | '\u{4e00}'..='\u{9fff}' // Han
        | '\u{ac00}'..='\u{d7a3}' // Hangul
    ) && !matches!(
        c,
        '\u{ad}' | '\u{aa}' | '\u{ba}' | '\u{b2}' | '\u{b3}' | '\u{b9}' | '\u{bc}'..='\u{be}'
    ) || matches!(c, 'а'..='я' | 'А'..='Я' | 'ß' | 'æ' | 'Æ' | 'ø' | 'Ø' | 'ł' | 'Ł' | 'ı' | 'đ' | 'Đ' | 'þ' | 'Þ' | 'ð')
        || c.to_lowercase()
            .next()
            .is_some_and(|l| rules.bare.contains_key(&l) || rules.like.contains_key(&l))
}

/// One word in two alphabets: a letter drawn like another stands in for it.
fn mixed(word: &str) -> bool {
    let latin = word.chars().any(|c| c.is_ascii_alphabetic());
    latin && word.chars().any(|c| ('\u{400}'..='\u{52f}').contains(&c))
}

/// The name reads like a credential, an account, a payment or an identity
/// field, or cannot be read for sure.
pub fn private(name: &str) -> bool {
    if !name.chars().all(readable) || name.split_whitespace().any(mixed) {
        return true;
    }
    let rules = rules();
    // As Python's casefold: ß is the one letter here that is not one letter.
    let low = name.to_lowercase().replace('ß', "ss");
    let as_is = |map: &HashMap<char, char>, text: &str| -> String {
        text.chars().map(|c| map.get(&c).copied().unwrap_or(c)).collect()
    };
    let bare = as_is(&rules.bare, &low);
    let readings = [as_is(&rules.like, &low), as_is(&rules.like, &bare), low, bare];
    readings.iter().any(|text| {
        rules.stems.iter().any(|s| text.contains(s))
            || text
                .split(|c: char| !(c.is_alphanumeric() || c == '_'))
                .any(|w| rules.words.contains(&w))
    })
}

/// A name as the brain's element table has it: one line, single spaces, at
/// most 200 characters. Empty when it holds nothing to read.
pub fn clean(name: &str) -> String {
    let line: String = name.chars().map(|c| if c.is_control() { ' ' } else { c }).collect();
    let line = line.split_whitespace().collect::<Vec<_>>().join(" ");
    line.chars().take(200).collect::<String>().trim_end().to_string()
}
