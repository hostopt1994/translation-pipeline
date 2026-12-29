package org.translationpipeline.reader;

import android.app.Activity;
import android.content.Intent;
import android.graphics.Point;
import android.os.Build;
import android.os.Bundle;
import android.view.View;
import android.view.WindowInsets;
import android.webkit.JavascriptInterface;
import android.webkit.WebResourceRequest;
import android.webkit.WebView;
import android.webkit.WebViewClient;

import com.google.android.gms.auth.api.identity.AuthorizationRequest;
import com.google.android.gms.auth.api.identity.AuthorizationResult;
import com.google.android.gms.auth.api.identity.Identity;
import com.google.android.gms.common.api.ApiException;
import com.google.android.gms.common.api.Scope;

import java.util.Collections;

public final class MainActivity extends Activity {
    private static final String LOCAL_ASSETS = "file:///android_asset/";
    private static final int GOOGLE_AUTH_REQUEST = 7301;
    private static final String DRIVE_APP_DATA_SCOPE = "https://www.googleapis.com/auth/drive.appdata";
    private WebView reader;
    private String pendingGoogleRequestId;
    private int statusBarInsetPx;
    private int navigationBarBottomInsetPx;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        reader = new WebView(this);
        reader.getSettings().setJavaScriptEnabled(true);
        reader.getSettings().setDomStorageEnabled(true);
        reader.addJavascriptInterface(new GoogleDriveAuthBridge(), "CommonTextsAndroidGoogleAuth");
        reader.setOverScrollMode(WebView.OVER_SCROLL_IF_CONTENT_SCROLLS);
        reader.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                String url = request.getUrl().toString();
                return !url.startsWith(LOCAL_ASSETS) || url.startsWith(LOCAL_ASSETS + "translation");
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                applyReaderTopInset();
            }
        });
        setContentView(reader);
        View decor = getWindow().getDecorView();
        decor.setOnApplyWindowInsetsListener((view, insets) -> {
            statusBarInsetPx = Build.VERSION.SDK_INT >= Build.VERSION_CODES.R
                    ? insets.getInsets(WindowInsets.Type.statusBars()).top
                    : insets.getSystemWindowInsetTop();
            navigationBarBottomInsetPx = Build.VERSION.SDK_INT >= Build.VERSION_CODES.R
                    ? insets.getInsets(WindowInsets.Type.navigationBars()).bottom
                    : insets.getSystemWindowInsetBottom();
            applyReaderTopInset();
            return insets;
        });
        decor.requestApplyInsets();
        reader.loadUrl(LOCAL_ASSETS + "index.html");
    }

    private final class GoogleDriveAuthBridge {
        @JavascriptInterface
        public void requestAccessToken(String requestId) {
            runOnUiThread(() -> authorizeGoogleDrive(requestId));
        }
    }

    private void authorizeGoogleDrive(String requestId) {
        if (reader == null || requestId == null || requestId.length() > 100) return;
        AuthorizationRequest request = AuthorizationRequest.builder()
                .setRequestedScopes(Collections.singletonList(new Scope(DRIVE_APP_DATA_SCOPE)))
                .build();
        Identity.getAuthorizationClient(this).authorize(request)
                .addOnSuccessListener(result -> handleAuthorizationResult(result, requestId))
                .addOnFailureListener(error -> sendGoogleAuthResult(requestId, null,
                        "Google Drive authorization failed: " + error.getMessage()));
    }

    private void handleAuthorizationResult(AuthorizationResult result, String requestId) {
        if (result.hasResolution()) {
            pendingGoogleRequestId = requestId;
            try {
                startIntentSenderForResult(result.getPendingIntent().getIntentSender(),
                        GOOGLE_AUTH_REQUEST, null, 0, 0, 0);
            } catch (Exception error) {
                pendingGoogleRequestId = null;
                sendGoogleAuthResult(requestId, null, "Could not open Google Drive authorization.");
            }
        } else {
            sendGoogleAuthResult(requestId, result.getAccessToken(), null);
        }
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode != GOOGLE_AUTH_REQUEST || pendingGoogleRequestId == null) return;
        String requestId = pendingGoogleRequestId;
        pendingGoogleRequestId = null;
        if (resultCode != RESULT_OK || data == null) {
            sendGoogleAuthResult(requestId, null, "Google Drive authorization was cancelled.");
            return;
        }
        try {
            AuthorizationResult result = Identity.getAuthorizationClient(this)
                    .getAuthorizationResultFromIntent(data);
            sendGoogleAuthResult(requestId, result.getAccessToken(), null);
        } catch (ApiException error) {
            sendGoogleAuthResult(requestId, null, "Google Drive authorization failed.");
        }
    }

    private void sendGoogleAuthResult(String requestId, String accessToken, String error) {
        if (reader == null) return;
        String token = accessToken == null ? "null" : org.json.JSONObject.quote(accessToken);
        String message = error == null ? "null" : org.json.JSONObject.quote(error);
        String id = org.json.JSONObject.quote(requestId);
        reader.post(() -> reader.evaluateJavascript(
                "if(window.__commonTextsGoogleAuthCallback){window.__commonTextsGoogleAuthCallback(" +
                        id + "," + token + "," + message + ");}", null));
    }

    private void applyReaderTopInset() {
        if (reader == null) return;
        reader.post(() -> {
            if (reader == null || reader.getUrl() == null) return;
            int[] readerLocation = new int[2];
            int[] windowLocation = new int[2];
            reader.getLocationOnScreen(readerLocation);
            getWindow().getDecorView().getLocationOnScreen(windowLocation);
            int readerTopInWindowPx = readerLocation[1] - windowLocation[1];
            int topGapPx = Math.max(0, statusBarInsetPx - readerTopInWindowPx);
            int topGapCssPx = Math.round(topGapPx / getResources().getDisplayMetrics().density);
            Point displaySize = new Point();
            getWindowManager().getDefaultDisplay().getRealSize(displaySize);
            int readerBottomScreenPx = readerLocation[1] + reader.getHeight();
            int navigationBarTopScreenPx = displaySize.y - navigationBarBottomInsetPx;
            int bottomGapPx = Math.max(0, readerBottomScreenPx - navigationBarTopScreenPx);
            int bottomGapCssPx = Math.round(bottomGapPx / getResources().getDisplayMetrics().density);
            String script = "if(document.body){document.body.style.setProperty(" +
                    "'--reader-top-gap','" + topGapCssPx + "px');document.body.style.setProperty(" +
                    "'--reader-bottom-gap','" + bottomGapCssPx + "px')}";
            reader.evaluateJavascript(script, null);
        });
    }

    @Override
    public void onBackPressed() {
        if (reader != null && reader.canGoBack()) {
            reader.goBack();
        } else {
            super.onBackPressed();
        }
    }

    @Override
    protected void onDestroy() {
        if (reader != null) {
            reader.destroy();
            reader = null;
        }
        super.onDestroy();
    }
}
