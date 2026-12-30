package com.ceratops.clauderelay;

import java.io.BufferedReader;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.IOException;
import java.net.Proxy;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.cert.CertificateException;
import java.security.cert.X509Certificate;
import java.util.concurrent.ConcurrentHashMap;
import java.util.Set;
import java.util.function.Consumer;
import javax.net.ssl.HttpsURLConnection;
import javax.net.ssl.SSLContext;
import javax.net.ssl.X509TrustManager;
import org.json.JSONObject;

final class RelayClient {
    private final URL endpoint;
    private final String token;
    private final byte[] pin;
    private final SSLContext tls;
    private final Set<HttpsURLConnection> connections = ConcurrentHashMap.newKeySet();
    private volatile boolean closed;

    RelayClient(JSONObject pairing) throws Exception {
        endpoint = new URL(pairing.getString("address"));
        if (!endpoint.toString().matches("https://[0-9.]+:8443")) {
            throw new IOException("Invalid relay address.");
        }
        token = pairing.optString("token");
        String fingerprint = pairing.getString("fingerprint");
        if (!fingerprint.matches("[0-9a-f]{64}")) throw new IOException("Invalid certificate fingerprint.");
        pin = new byte[32];
        for (int i = 0; i < pin.length; i++) {
            pin[i] = (byte) Integer.parseInt(fingerprint.substring(i * 2, i * 2 + 2), 16);
        }
        tls = SSLContext.getInstance("TLS");
        tls.init(null, new X509TrustManager[]{new X509TrustManager() {
            public void checkServerTrusted(X509Certificate[] chain, String type) throws CertificateException {
                checkCertificate(chain);
            }
            public void checkClientTrusted(X509Certificate[] chain, String type) throws CertificateException {
                throw new CertificateException("Client certificates are unsupported.");
            }
            public X509Certificate[] getAcceptedIssuers() { return new X509Certificate[0]; }
        }}, null);
    }

    // The QR is the trust anchor. HTTPS still checks the IP against the certificate SAN.
    private void checkCertificate(X509Certificate[] chain) throws CertificateException {
        if (chain == null || chain.length != 1) throw new CertificateException("Unexpected relay chain.");
        chain[0].checkValidity();
        try {
            byte[] actual = MessageDigest.getInstance("SHA-256").digest(chain[0].getEncoded());
            if (!MessageDigest.isEqual(pin, actual)) throw new CertificateException("Relay certificate changed.");
        } catch (java.security.NoSuchAlgorithmException e) {
            throw new CertificateException(e);
        }
    }

    JSONObject connect(String code) throws Exception {
        return request("/pair", new JSONObject().put("code", code));
    }

    JSONObject request(String path, JSONObject body) throws Exception {
        JSONObject[] result = new JSONObject[1];
        stream(path, body, value -> result[0] = value);
        return result[0];
    }

    void stream(String path, JSONObject body, Consumer<JSONObject> receive) throws Exception {
        HttpsURLConnection connection = (HttpsURLConnection) new URL(endpoint, path).openConnection(Proxy.NO_PROXY);
        connections.add(connection);
        try {
            if (closed) throw new IOException("Connection closed.");
            connection.setSSLSocketFactory(tls.getSocketFactory());
            connection.setInstanceFollowRedirects(false);
            connection.setConnectTimeout(10000);
            connection.setReadTimeout(path.equals("/turn") ? 0 : 20000);
            connection.setRequestMethod("POST");
            connection.setRequestProperty("Content-Type", "application/json");
            if (!token.isEmpty()) connection.setRequestProperty("Authorization", "Bearer " + token);
            connection.setDoOutput(true);
            byte[] data = body.toString().getBytes(StandardCharsets.UTF_8);
            // Fixed length disables transparent retries of a POST after a dropped connection.
            connection.setFixedLengthStreamingMode(data.length);
            try (java.io.OutputStream out = connection.getOutputStream()) {
                out.write(data);
            }
            int status = connection.getResponseCode();
            InputStream input = status == 200 ? connection.getInputStream() : connection.getErrorStream();
            if (input == null) throw new IOException("Relay returned HTTP " + status);
            boolean complete = false;
            try (BufferedReader reader = new BufferedReader(new InputStreamReader(input, StandardCharsets.UTF_8))) {
                String line;
                while ((line = reader.readLine()) != null) {
                    JSONObject message = new JSONObject(line);
                    if (status != 200) throw new IOException(message.optString("message", "Relay error"));
                    receive.accept(message);
                    String type = message.optString("type");
                    complete = !path.equals("/turn") || type.equals("done") ||
                        type.equals("error") || type.equals("cancelled");
                }
            }
            if (!complete) throw new IOException("Connection lost. Reopen the session to check its history.");
        } finally {
            connections.remove(connection);
            connection.disconnect();
        }
    }

    void close() {
        closed = true;
        for (HttpsURLConnection connection : connections) connection.disconnect();
    }
}
