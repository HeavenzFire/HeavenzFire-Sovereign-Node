import {encodeJson,decodeGlyphs,STATE_GLYPHS,EVENT_GLYPHS} from "./glyph-codec.browser.mjs";
const $=id=>document.getElementById(id);
let lastDecoded=null;
function status(message,isError=false){$("status").textContent=message;$("status").style.color=isError?"#ffb6a8":"#d4e2bc";}
function download(name,text,mime){
 const blob=new Blob([text],{type:mime}),url=URL.createObjectURL(blob),a=document.createElement("a");
 a.href=url;a.download=name;a.click();URL.revokeObjectURL(url);
}
function eventGlyph(event){return EVENT_GLYPHS[String(event).toLowerCase()]||EVENT_GLYPHS.unknown;}
function renderMetadata(decoded){
 const state=Object.entries(STATE_GLYPHS).find(([,glyph])=>glyph===decoded.state_glyph)?.[0]||"unknown";
 const event=Object.entries(EVENT_GLYPHS).find(([,glyph])=>glyph===decoded.event_glyph)?.[0]||"unknown";
 $("metadata").textContent="State "+decoded.state_glyph+" ("+state+")  ·  Event "+decoded.event_glyph+" ("+event+")  ·  SHA-256 "+decoded.sha256;
}
$("encodeButton").addEventListener("click",async()=>{
 try{
  const source=$("jsonInput").value;
  const parsed=JSON.parse(source);
  const event=String(parsed.event??$("eventInput").value);
  $("glyphInput").value=await encodeJson(source,$("stateInput").value,event);
  lastDecoded=null;status("Encoded. The source JSON text was not normalized or rewritten.");
  await inspect();
 }catch(error){status(error.message,true);}
});
async function inspect(){
 try{
  lastDecoded=await decodeGlyphs($("glyphInput").value.trim());
  $("restoredOutput").value=lastDecoded.original_json;
  renderMetadata(lastDecoded);
  status("Integrity verified. Exact original JSON restored successfully.");
  return lastDecoded;
 }catch(error){lastDecoded=null;$("metadata").textContent="";status(error.message,true);throw error;}
}
$("inspectButton").addEventListener("click",()=>inspect().catch(()=>{}));
$("copyButton").addEventListener("click",async()=>{
 try{await navigator.clipboard.writeText($("glyphInput").value.trim());status("Glyph record copied to clipboard.");}
 catch(error){status("Clipboard unavailable: "+error.message,true);}
});
$("exportButton").addEventListener("click",()=>{
 const value=$("glyphInput").value.trim();
 if(!value){status("No glyph record to export.",true);return;}
 download("cdef-record.glyph",value+"\n","text/plain;charset=utf-8");status("Glyph record exported.");
});
$("restoreButton").addEventListener("click",async()=>{
 try{const decoded=await inspect();download("cdef-restored.json",decoded.original_json,"application/json;charset=utf-8");status("Original JSON restored and exported. No runtime state was changed.");}
 catch{}
});
$("copyJsonButton").addEventListener("click",async()=>{
 try{if(!$("restoredOutput").value)await inspect();await navigator.clipboard.writeText($("restoredOutput").value);status("Restored JSON copied.");}
 catch(error){status(error.message,true);}
});
$("downloadJsonButton").addEventListener("click",async()=>{
 try{if(!$("restoredOutput").value)await inspect();download("cdef-restored.json",$("restoredOutput").value,"application/json;charset=utf-8");status("Restored JSON downloaded.");}
 catch(error){status(error.message,true);}
});
$("fileInput").addEventListener("change",async event=>{
 const file=event.target.files?.[0];if(!file)return;
 $("glyphInput").value=await file.text();await inspect().catch(()=>{});
});
