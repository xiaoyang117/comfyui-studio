// The source has one mixed feature field, not a separate outfit column. Keep the
// two automatic selections conservative. Unclassified originals stay visible.
const outfit = /\b(?:clothes|clothing|costumes?|outfits?|uniforms?|serafuku|sailor suits?|armor|armour|breastplates?|gauntlets?|pauldrons?|greaves|dress(?:es)?|gowns?|skirts?|miniskirts?|shirts?|t-shirts?|blouses?|sleeves?|jackets?|coats?|sweaters?|cardigans?|hoodies?|vests?|tops?|camisoles?|tunics?|turtlenecks?|pants|trousers|jeans|shorts|leggings|pantyhose|thighhighs|kneehighs|stockings?|socks?|tights|boots?|shoes?|heels?|sandals?|footwear|sneakers?|gloves?|mittens?|suits?|swimsuits?|swimwear|bikinis?|leotards?|bodysuits?|underwear|panties|bras?|lingerie|corsets?|aprons?|robes?|capes?|cloaks?|kimono|yukata|hakama|haori|obi|qipao|cheongsam|hanfu|hats?|caps?|hoods?|helmets?|berets?|bonnets?|crowns?|tiaras?|veils?|headdress(?:es)?|headwear|headgear|ribbons?|bows?|hairbands?|headbands?|hairclips?|hairpins?|scrunchies|ornaments?|hair tubes?|hair flowers?|hair bells?|hair sticks?|hair ties?|neckwear|neckties?|ties?|scarves|scarf|collars?|cuffs?|straps?|garters?|suspenders?|belts?|buckles?|pouches?|bags?|jewelry|earrings?|necklaces?|pendants?|chokers?|bracelets?|anklets?|armlets?|rings?|piercings?|glasses|eyewear|sunglasses|goggles|eyepatches?|eyepatch|masks?|headphones|headsets?|badges?|brooch(?:es)?|trim|frills?|lace|epaulettes?|cutouts?|buttons?|zippers?|maid|miko|nun|habit|formal|sleeveless|off shoulder|zettai ryouiki)\b/;
const body = /\b(?:hair|eyes?|pupils?|sclera|eyebrows?|eyelashes|bangs|twintails?|ponytails?|braids?|sidelocks?|ahoge|sideburns|antennae|horns?|ears?|fangs?|teeth|wings?|tails?|claws?|scales|fur|skin|freckles|moles?|tattoos?|scars?|beards?|goatees?|mustache|stubble|breasts?|chest|pectorals?|abs|muscular|lips|fingernails|heterochromia|elf|android)\b/;
const bodyTerms = new Set(['double bun','bob cut','hime cut','one side up','two side up','twin drills','hair intakes','no humans','virtual youtuber','facial mark','forehead mark','halo','thick thighs','pointed nose','dark-skinned female','dark-skinned male']);
const external = /\b(?:fake|holding|hand on|covering|bare|exposed|covered|underboob|cleavage|between breasts)\b/;
const norm = s => s.trim().replaceAll('_',' ').toLowerCase().replace(/\s+/g,' ');
const split = s => (s || '').split(/[,，\n]/).map(t=>t.trim()).filter(Boolean);
export function groupTags(item) {
  const result = {identity:[], appearance:[], outfit:[], other:[]}, seen = new Set();
  function add(group, text) {
    const key=norm(text);
    if (!seen.has(key)) {seen.add(key); result[group].push(text);}
  }
  for (const t of split(item.character_tags || item.name)) add('identity',t);
  for (const t of split(item.feature_tags)) {
    const key=norm(t);
    const group = outfit.test(key) || /^fake .*ears$/.test(key) ? 'outfit'
      : !external.test(key) && (body.test(key) || bodyTerms.has(key) || /^\d+(girls?|boys?|others?)$/.test(key) || /^(?:cat|fox|rabbit|dog|horse|dragon|demon|monster) (girl|boy)$/.test(key)) ? 'appearance' : 'other';
    add(group,t);
  }
  return result;
}
export function draftText(tags, withOutfit) {
  return [...tags.identity,...tags.appearance,...(withOutfit ? tags.outfit : [])].join(', ');
}
