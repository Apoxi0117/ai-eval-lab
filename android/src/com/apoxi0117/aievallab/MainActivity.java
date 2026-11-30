package com.apoxi0117.aievallab;

import android.app.Activity;
import android.content.Intent;
import android.database.Cursor;
import android.graphics.Insets;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.provider.OpenableColumns;
import android.view.WindowInsets;
import android.webkit.JavascriptInterface;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebView;
import android.webkit.WebViewClient;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URI;
import java.net.SocketTimeoutException;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.util.Collections;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

public final class MainActivity extends Activity {
    private static final String ORIGIN = "https://appassets.androidplatform.net";
    private static final int OPEN_FILE = 41;
    private static final int SAVE_FILE = 42;
    private static final int MAX_BYTES = 2 * 1024 * 1024;
    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private WebView web;
    private String pendingExport;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        web = new WebView(this);
        web.getSettings().setJavaScriptEnabled(true);
        web.getSettings().setDomStorageEnabled(true);
        web.getSettings().setAllowFileAccess(false);
        web.getSettings().setAllowContentAccess(false);
        web.getSettings().setSupportMultipleWindows(false);
        web.getSettings().setMixedContentMode(android.webkit.WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                return true;
            }

            @Override
            public WebResourceResponse shouldInterceptRequest(WebView view, WebResourceRequest request) {
                Uri url = request.getUrl();
                String path = url.getPath();
                if (!"https".equals(url.getScheme()) || !"appassets.androidplatform.net".equals(url.getHost())
                        || path == null || !path.matches("/[a-z]+\\.(html|css|js)")) {
                    return blocked();
                }
                String mime = path.endsWith(".html") ? "text/html"
                        : path.endsWith(".css") ? "text/css" : "text/javascript";
                try {
                    return new WebResourceResponse(mime, "UTF-8", getAssets().open("web" + path));
                } catch (IOException error) {
                    return blocked();
                }
            }
        });
        web.addJavascriptInterface(new LabBridge(), "AndroidLab");
        setContentView(web);
        if (Build.VERSION.SDK_INT >= 35) {
            web.setOnApplyWindowInsetsListener((view, insets) -> {
                Insets bars = insets.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout());
                Insets keyboard = insets.getInsets(WindowInsets.Type.ime());
                view.setPadding(bars.left, bars.top, bars.right, Math.max(bars.bottom, keyboard.bottom));
                return insets;
            });
        }
        web.loadUrl(ORIGIN + "/index.html");
    }

    private static WebResourceResponse blocked() {
        return new WebResourceResponse("text/plain", "UTF-8", 403, "Forbidden", Collections.emptyMap(),
                new ByteArrayInputStream(new byte[0]));
    }

    private final class LabBridge {
        @JavascriptInterface
        public void openFile() {
            runOnUiThread(() -> {
                Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT);
                intent.addCategory(Intent.CATEGORY_OPENABLE);
                intent.setType("*/*");
                startActivityForResult(intent, OPEN_FILE);
            });
        }

        @JavascriptInterface
        public void saveFile(String name, String mime, String text) {
            runOnUiThread(() -> {
                if (pendingExport != null) return;
                pendingExport = text;
                Intent intent = new Intent(Intent.ACTION_CREATE_DOCUMENT);
                intent.addCategory(Intent.CATEGORY_OPENABLE);
                intent.setType(mime);
                intent.putExtra(Intent.EXTRA_TITLE, name);
                startActivityForResult(intent, SAVE_FILE);
            });
        }

        @JavascriptInterface
        public void request(String id, String endpoint, String key, String payload) {
            worker.execute(() -> {
                JSONObject result;
                try {
                    result = requestReply(endpoint, key, payload);
                } catch (SocketTimeoutException error) {
                    result = failure("API 请求超时。", true);
                } catch (IOException | JSONException | IllegalArgumentException error) {
                    result = failure("无法读取 API 响应，请检查地址、网络或返回格式。", true);
                }
                emit("receiveApi", id, result.toString());
            });
        }
    }

    private static JSONObject requestReply(String endpoint, String key, String payload)
            throws IOException, JSONException {
        URI uri = URI.create(endpoint);
        if (!"https".equals(uri.getScheme()) || uri.getHost() == null || uri.getUserInfo() != null
                || uri.getRawQuery() != null || uri.getRawFragment() != null || !uri.getPath().endsWith("/chat/completions")
                || key.isEmpty() || !key.matches("[!-~]+")) {
            return failure("需要有效的 HTTPS API 地址和 API Key。", true);
        }
        HttpURLConnection connection = (HttpURLConnection) uri.toURL().openConnection();
        connection.setInstanceFollowRedirects(false);
        connection.setConnectTimeout(5000);
        connection.setReadTimeout(30000);
        connection.setRequestMethod("POST");
        connection.setRequestProperty("Authorization", "Bearer " + key);
        connection.setRequestProperty("Content-Type", "application/json");
        connection.setDoOutput(true);
        byte[] body = payload.getBytes(StandardCharsets.UTF_8);
        connection.setFixedLengthStreamingMode(body.length);
        long started = android.os.SystemClock.elapsedRealtime();
        try {
            try (OutputStream output = connection.getOutputStream()) {
                output.write(body);
            }
            int status = connection.getResponseCode();
            if (status < 200 || status >= 300) {
                String hint = status == 401 || status == 403 ? "请检查 API Key 和权限。"
                        : status == 429 ? "请检查余额和频率限制。" : "请检查模型 ID、地址和服务状态。";
                return failure("HTTP " + status + "。" + hint, status >= 300 && status < 500);
            }
            String response;
            try (InputStream input = connection.getInputStream()) {
                response = readText(input);
            }
            JSONObject bodyJson = new JSONObject(response);
            JSONArray choices = bodyJson.getJSONArray("choices");
            JSONObject choice = choices.getJSONObject(0);
            JSONObject message = choice.getJSONObject("message");
            JSONArray toolCalls = message.optJSONArray("tool_calls");
            if (!message.has("content") && !message.has("refusal") && toolCalls == null) {
                return failure("API 没有返回 Chat Completions 文本。", true);
            }
            Object answer = message.isNull("content") ? message.opt("refusal") : message.get("content");
            if (answer != null && answer != JSONObject.NULL && !(answer instanceof String)) {
                return failure("API 返回的回答不是文本。", true);
            }
            JSONObject result = new JSONObject().put("actual", answer == null || answer == JSONObject.NULL ? "" : answer)
                    .put("reason", choice.optString("finish_reason", ""))
                    .put("latency_ms", android.os.SystemClock.elapsedRealtime() - started)
                    .put("tool_calls", toolCalls == null ? 0 : toolCalls.length());
            if (toolCalls != null && toolCalls.length() == 1) {
                JSONObject call = toolCalls.getJSONObject(0).getJSONObject("function");
                try {
                    result.put("tool_actual", new JSONObject().put("name", call.getString("name"))
                            .put("arguments", new JSONObject(call.getString("arguments"))).toString());
                } catch (JSONException invalidCall) {
                    result.put("tool_actual", "");
                }
            }
            JSONObject usage = bodyJson.optJSONObject("usage");
            if (usage != null) {
                Object total = usage.opt("total_tokens");
                Object cost = usage.opt("cost");
                if (total instanceof Number && ((Number) total).longValue() >= 0) result.put("total_tokens", total);
                if (cost instanceof Number && ((Number) cost).doubleValue() >= 0) result.put("cost_usd", cost);
            }
            return result;
        } finally {
            connection.disconnect();
        }
    }

    private static JSONObject failure(String message, boolean stop) {
        JSONObject result = new JSONObject();
        try {
            result.put("error", message).put("stop", stop);
        } catch (JSONException impossible) {
            throw new IllegalStateException(impossible);
        }
        return result;
    }

    @Override
    protected void onActivityResult(int request, int result, Intent data) {
        super.onActivityResult(request, result, data);
        String export = pendingExport;
        if (request == SAVE_FILE) pendingExport = null;
        if (result != RESULT_OK || data == null || data.getData() == null) return;
        Uri uri = data.getData();
        if (request == OPEN_FILE) {
            worker.execute(() -> {
                try (InputStream input = getContentResolver().openInputStream(uri)) {
                    String name = "dataset.csv";
                    try (Cursor cursor = getContentResolver().query(uri, new String[]{OpenableColumns.DISPLAY_NAME},
                            null, null, null)) {
                        if (cursor != null && cursor.moveToFirst()) name = cursor.getString(0);
                    }
                    emit("receiveImport", name, readText(input));
                } catch (IOException | RuntimeException error) {
                    emit("showNotice", "读取失败。文件需为 UTF-8 且小于 2 MB。");
                }
            });
        } else if (request == SAVE_FILE && export != null) {
            worker.execute(() -> {
                try (OutputStream output = getContentResolver().openOutputStream(uri, "w")) {
                    if (output == null) throw new IOException("No output");
                    output.write(export.getBytes(StandardCharsets.UTF_8));
                    emit("showNotice", "文件已保存。");
                } catch (IOException | RuntimeException error) {
                    emit("showNotice", "保存文件失败。");
                }
            });
        }
    }

    private static String readText(InputStream input) throws IOException {
        if (input == null) throw new IOException("No input");
        ByteArrayOutputStream buffer = new ByteArrayOutputStream();
        byte[] bytes = new byte[8192];
        int count;
        while ((count = input.read(bytes)) != -1) {
            if (buffer.size() + count > MAX_BYTES) throw new IOException("File too large");
            buffer.write(bytes, 0, count);
        }
        return StandardCharsets.UTF_8.newDecoder().decode(ByteBuffer.wrap(buffer.toByteArray())).toString();
    }

    private void emit(String function, String... args) {
        StringBuilder js = new StringBuilder("window.").append(function).append('(');
        for (int index = 0; index < args.length; index++) {
            if (index > 0) js.append(',');
            js.append(JSONObject.quote(args[index]).replace("\u2028", "\\u2028").replace("\u2029", "\\u2029"));
        }
        js.append(");");
        runOnUiThread(() -> {
            if (!isDestroyed()) web.evaluateJavascript(js.toString(), null);
        });
    }

    @Override
    protected void onDestroy() {
        worker.shutdownNow();
        web.removeJavascriptInterface("AndroidLab");
        web.destroy();
        super.onDestroy();
    }
}
