use crate::hub::PetHub;
use futures_util::{SinkExt, StreamExt};
use serde_json::{json, Value};
use std::sync::atomic::Ordering;
use std::sync::Arc;
use std::time::Duration;
use tokio::sync::mpsc;
use tokio_tungstenite::tungstenite::client::IntoClientRequest;
use tokio_tungstenite::tungstenite::http::{HeaderName, HeaderValue};
use tokio_tungstenite::tungstenite::Message;

pub async fn run_ws_client(
    hub: Arc<PetHub>,
    mut out_rx: mpsc::UnboundedReceiver<Value>,
) {
    let url = hub.server_ws_url();
    if url.is_empty() {
        while out_rx.recv().await.is_some() {}
        return;
    }

    let mut backoff_sec = 1u64;
    loop {
        let mut req = match url.clone().into_client_request() {
            Ok(r) => r,
            Err(_) => {
                tokio::time::sleep(Duration::from_secs(10)).await;
                continue;
            }
        };
        let token = hub.token();
        if !token.is_empty() {
            if let Ok(val) = HeaderValue::from_str(&format!("Bearer {}", token)) {
                req.headers_mut()
                    .insert(HeaderName::from_static("authorization"), val);
            }
        }

        match tokio_tungstenite::connect_async(req).await {
            Ok((ws_stream, _)) => {
                backoff_sec = 1;
                hub.ws_connected.store(true, Ordering::Relaxed);

                let (mut sink, mut stream) = ws_stream.split();
                let hello = json!({
                    "type": "hello",
                    "client": "albedo-pet",
                    "version": env!("CARGO_PKG_VERSION"),
                    "dnd": hub.dnd.load(Ordering::Relaxed),
                    "character": hub.character_hello,
                    "state": hub.current_state(),
                });
                let _ = sink.send(Message::Text(hello.to_string())).await;

                let mut ping_tick = tokio::time::interval(Duration::from_secs(25));
                ping_tick.tick().await;

                loop {
                    tokio::select! {
                        maybe_out = out_rx.recv() => {
                            let Some(val) = maybe_out else { return; };
                            if sink.send(Message::Text(val.to_string())).await.is_err() {
                                break;
                            }
                        }
                        _ = ping_tick.tick() => {
                            let ping = json!({"type": "ping"}).to_string();
                            if sink.send(Message::Text(ping)).await.is_err() {
                                break;
                            }
                        }
                        maybe_in = stream.next() => {
                            match maybe_in {
                                Some(Ok(Message::Text(txt))) => {
                                    if let Ok(msg) = serde_json::from_str::<Value>(&txt) {
                                        handle_server_message(&hub, msg);
                                    }
                                }
                                Some(Ok(Message::Ping(data))) => {
                                    let _ = sink.send(Message::Pong(data)).await;
                                }
                                Some(Ok(Message::Close(_))) | None | Some(Err(_)) => {
                                    break;
                                }
                                _ => {}
                            }
                        }
                    }
                }

                hub.ws_connected.store(false, Ordering::Relaxed);
            }
            Err(_) => {
                hub.ws_connected.store(false, Ordering::Relaxed);
            }
        }

        tokio::time::sleep(Duration::from_secs(backoff_sec)).await;
        backoff_sec = (backoff_sec * 2).min(20);
    }
}

fn handle_server_message(hub: &PetHub, msg: Value) {
    let mtype = msg.get("type").and_then(|v| v.as_str()).unwrap_or("");
    match mtype {
        "welcome" => {
            if let Some(items) = msg.get("history").and_then(|v| v.as_array()) {
                hub.set_history(items.clone());
                hub.push_ui_event(&json!({ "type": "history" }));
            }
            if let Some(st) = msg.get("state") {
                let merged = hub.merge_state_patch(st);
                hub.push_ui_event(&json!({ "type": "state", "state": merged }));
            }
        }
        "say" => {
            if let Some(mood) = msg.get("mood").and_then(|v| v.as_str()) {
                let merged = hub.merge_state_patch(&json!({ "mood": mood }));
                hub.push_ui_event(&json!({ "type": "state", "state": merged }));
            }
            if let Some(text) = msg.get("text").and_then(|v| v.as_str()) {
                hub.push_history(json!({
                    "id": msg.get("id").cloned().unwrap_or(Value::Null),
                    "role": "assistant",
                    "text": text,
                    "mood": msg.get("mood").cloned().unwrap_or(Value::Null),
                    "ts": msg.get("ts").cloned().unwrap_or(Value::Null),
                }));
            }
            hub.push_ui_event(&msg);
        }
        "emote" => {
            if let Some(mood) = msg.get("mood").and_then(|v| v.as_str()) {
                let merged = hub.merge_state_patch(&json!({ "mood": mood }));
                hub.push_ui_event(&json!({ "type": "state", "state": merged }));
            }
            hub.push_ui_event(&msg);
        }
        "dress" => {
            if let Some(patch) = msg.get("state") {
                let merged = hub.merge_state_patch(patch);
                hub.push_ui_event(&json!({ "type": "state", "state": merged }));
            }
        }
        "chat_ack" => {
            if let Some(entry) = msg.get("entry") {
                hub.push_history(entry.clone());
            }
            hub.push_ui_event(&msg);
        }
        "system_notice" => {
            hub.push_ui_event(&msg);
        }
        _ => {}
    }
}
