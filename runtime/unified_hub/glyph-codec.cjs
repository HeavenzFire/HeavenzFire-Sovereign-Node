'use strict';
const crypto = require('node:crypto');
const FORMAT='HF-CDEF-GLYPH/1';
const MAX_RECORD_BYTES=160_000;
const NIBBLES=Array.from('𓀀𓀁𓀂𓀃𓀄𓀅𓀆𓀇𓀈𓀉𓀊𓀋𓀌𓀍𓀎𓀏');
const NIBBLE_TO_VALUE=new Map(NIBBLES.map((glyph,index)=>[glyph,index]));
const STATE_GLYPHS=Object.freeze({
 pending:'𓏤',ready:'𓊹',awaiting_guardian:'𓋹',approved:'𓂻',leased:'𓉐',
 awaiting_verification:'𓇳',completed:'𓆣',failed:'𓃹',cancelled:'𓈖',
 blocked:'𓂀',upstream_blocked:'𓊖',unschedulable:'𓏛',unknown:'𓐍'
});
const EVENT_GLYPHS=Object.freeze({
 task_authorized:'𓍿',guardian_approved:'𓍿',task_claimed:'𓂡',task_completed:'𓆑',lease_issued:'𓂡',output_submitted:'𓇯',
 independent_verification:'𓇼',task_cancelled:'𓈗',
 dependency_blocked:'𓊃',lease_expired:'𓏲',unknown:'𓐍'
});
class GlyphCodecError extends Error { constructor(message){super(message);this.name='GlyphCodecError';} }
function sha256(raw){return crypto.createHash('sha256').update(raw).digest('hex');}
function bytesToGlyphs(raw){let out='';for(const byte of raw)out+=NIBBLES[byte>>4]+NIBBLES[byte&15];return out;}
function glyphsToBytes(value){
 if([...value].length%2)throw new GlyphCodecError('glyph payload has an incomplete byte');
 const chars=[...value],out=Buffer.alloc(chars.length/2);
 for(let i=0;i<chars.length;i+=2){
  const hi=NIBBLE_TO_VALUE.get(chars[i]),lo=NIBBLE_TO_VALUE.get(chars[i+1]);
  if(hi===undefined||lo===undefined)throw new GlyphCodecError('glyph payload contains an unknown symbol');
  out[i/2]=(hi<<4)|lo;
 }
 return out;
}
function encodeJson(originalJson,state='unknown',event='unknown'){
 if(typeof originalJson!=='string')throw new GlyphCodecError('original_json must be a string');
 const raw=Buffer.from(originalJson,'utf8');
 if(raw.length>MAX_RECORD_BYTES)throw new GlyphCodecError('record exceeds '+MAX_RECORD_BYTES+' UTF-8 bytes');
 let parsed;try{parsed=JSON.parse(originalJson);}catch{throw new GlyphCodecError('original_json must contain valid JSON');}
 if(parsed===null||typeof parsed!=='object')throw new GlyphCodecError('record JSON must be an object or array');
 const sg=STATE_GLYPHS[String(state).toLowerCase()]||STATE_GLYPHS.unknown;
 const eg=EVENT_GLYPHS[String(event).toLowerCase()]||EVENT_GLYPHS.unknown;
 return FORMAT+':'+sg+':'+eg+':'+bytesToGlyphs(raw)+':'+sha256(raw);
}
function decodeGlyphs(glyphRecord){
 if(typeof glyphRecord!=='string')throw new GlyphCodecError('glyph_record must be a string');
 const parts=glyphRecord.split(':');
 if(parts.length!==5||parts[0]!==FORMAT)throw new GlyphCodecError('unsupported glyph record format');
 const [,sg,eg,payload,expected]=parts;
 if(!Object.values(STATE_GLYPHS).includes(sg)||!Object.values(EVENT_GLYPHS).includes(eg))throw new GlyphCodecError('unknown state or event glyph');
 const raw=glyphsToBytes(payload);
 if(raw.length>MAX_RECORD_BYTES)throw new GlyphCodecError('restored record exceeds '+MAX_RECORD_BYTES+' UTF-8 bytes');
 const actual=sha256(raw);if(actual!==expected)throw new GlyphCodecError('glyph payload checksum mismatch');
 const originalJson=raw.toString('utf8');let restored;
 if(!Buffer.from(originalJson,'utf8').equals(raw))throw new GlyphCodecError('restored payload is not valid UTF-8 JSON');
 try{restored=JSON.parse(originalJson);}catch{throw new GlyphCodecError('restored payload is not valid UTF-8 JSON');}
 if(restored===null||typeof restored!=='object')throw new GlyphCodecError('restored JSON must be an object or array');
 return {format:FORMAT,state_glyph:sg,event_glyph:eg,original_json:originalJson,restored,sha256:actual,integrity:'verified'};
}
function glyphRecord(record){
 const originalJson=JSON.stringify(record),state=String(record.status??record.state??'unknown'),event=String(record.event??'unknown');
 const encoded=encodeJson(originalJson,state,event);
 return {state,state_glyph:STATE_GLYPHS[state.toLowerCase()]||STATE_GLYPHS.unknown,event,event_glyph:EVENT_GLYPHS[event.toLowerCase()]||EVENT_GLYPHS.unknown,glyph_record:encoded,sha256:sha256(Buffer.from(originalJson,'utf8'))};
}
module.exports={FORMAT,NIBBLES,STATE_GLYPHS,EVENT_GLYPHS,GlyphCodecError,encodeJson,decodeGlyphs,glyphRecord};
