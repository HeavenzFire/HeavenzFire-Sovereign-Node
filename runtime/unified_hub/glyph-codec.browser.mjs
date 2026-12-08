const FORMAT = "HF-CDEF-GLYPH/1";
const MAX_RECORD_BYTES = 160_000;
export const NIBBLES = Array.from("𓀀𓀁𓀂𓀃𓀄𓀅𓀆𓀇𓀈𓀉𓀊𓀋𓀌𓀍𓀎𓀏");
export const STATE_GLYPHS = Object.freeze({
  pending:"𓏤", ready:"𓊹", awaiting_guardian:"𓋹", approved:"𓂻",
  leased:"𓉐", awaiting_verification:"𓇳", completed:"𓆣",
  failed:"𓃹", cancelled:"𓈖", blocked:"𓂀", upstream_blocked:"𓊖",
  unschedulable:"𓏛", unknown:"𓐍"
});
export const EVENT_GLYPHS = Object.freeze({
  task_authorized:"𓍿", guardian_approved:"𓍿", task_claimed:"𓂡",
  task_completed:"𓆑", lease_issued:"𓂡", output_submitted:"𓇯", independent_verification:"𓇼",
  task_cancelled:"𓈗", dependency_blocked:"𓊃",
  lease_expired:"𓏲", unknown:"𓐍"
});
const REVERSE = new Map(NIBBLES.map((glyph,index)=>[glyph,index]));
export class GlyphCodecError extends Error {
  constructor(message){super(message);this.name="GlyphCodecError";}
}
async function digest(raw){
  const result=await crypto.subtle.digest("SHA-256",raw);
  return Array.from(new Uint8Array(result),b=>b.toString(16).padStart(2,"0")).join("");
}
function bytesToGlyphs(raw){
  let out="";
  for(const byte of raw)out+=NIBBLES[byte>>4]+NIBBLES[byte&15];
  return out;
}
function glyphsToBytes(payload){
  const chars=Array.from(payload);
  if(chars.length%2)throw new GlyphCodecError("glyph payload has an incomplete byte");
  const out=new Uint8Array(chars.length/2);
  for(let i=0;i<chars.length;i+=2){
    const hi=REVERSE.get(chars[i]),lo=REVERSE.get(chars[i+1]);
    if(hi===undefined||lo===undefined)throw new GlyphCodecError("glyph payload contains an unknown symbol");
    out[i/2]=(hi<<4)|lo;
  }
  return out;
}
export async function encodeJson(originalJson,state="unknown",event="unknown"){
  if(typeof originalJson!=="string")throw new GlyphCodecError("original_json must be a string");
  let parsed;
  try{parsed=JSON.parse(originalJson);}catch{throw new GlyphCodecError("original_json must contain valid JSON");}
  if(parsed===null||typeof parsed!=="object")throw new GlyphCodecError("record JSON must be an object or array");
  const raw=new TextEncoder().encode(originalJson);
  if(raw.length>MAX_RECORD_BYTES)throw new GlyphCodecError("record exceeds "+MAX_RECORD_BYTES+" UTF-8 bytes");
  const sg=STATE_GLYPHS[String(state).toLowerCase()]||STATE_GLYPHS.unknown;
  const eg=EVENT_GLYPHS[String(event).toLowerCase()]||EVENT_GLYPHS.unknown;
  return FORMAT+":"+sg+":"+eg+":"+bytesToGlyphs(raw)+":"+await digest(raw);
}
export async function decodeGlyphs(glyphRecord){
  if(typeof glyphRecord!=="string")throw new GlyphCodecError("glyph_record must be a string");
  const parts=glyphRecord.split(":");
  if(parts.length!==5||parts[0]!==FORMAT)throw new GlyphCodecError("unsupported glyph record format");
  const [,sg,eg,payload,expected]=parts;
  if(!Object.values(STATE_GLYPHS).includes(sg)||!Object.values(EVENT_GLYPHS).includes(eg))throw new GlyphCodecError("unknown state or event glyph");
  const raw=glyphsToBytes(payload);
  if(raw.length>MAX_RECORD_BYTES)throw new GlyphCodecError("restored record exceeds "+MAX_RECORD_BYTES+" UTF-8 bytes");
  if(await digest(raw)!==expected)throw new GlyphCodecError("glyph payload checksum mismatch");
  let originalJson,restored;
  try{
    originalJson=new TextDecoder("utf-8",{fatal:true}).decode(raw);
    restored=JSON.parse(originalJson);
  }catch{throw new GlyphCodecError("restored payload is not valid UTF-8 JSON");}
  if(restored===null||typeof restored!=="object")throw new GlyphCodecError("restored JSON must be an object or array");
  return {format:FORMAT,state_glyph:sg,event_glyph:eg,original_json:originalJson,restored,sha256:expected,integrity:"verified"};
}
