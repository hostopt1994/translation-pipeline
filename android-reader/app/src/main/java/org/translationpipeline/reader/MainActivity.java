package org.translationpipeline.reader;

import android.app.Activity;
import android.os.Bundle;
import android.webkit.WebResourceRequest;
import android.webkit.WebView;
import android.webkit.WebViewClient;

public final class MainActivity extends Activity {
    private static final String LOCAL_ASSETS = "file:///android_asset/";
    private WebView reader;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        reader = new WebView(this);
        reader.getSettings().setJavaScriptEnabled(true);
        reader.getSettings().setDomStorageEnabled(true);
        reader.setOverScrollMode(WebView.OVER_SCROLL_IF_CONTENT_SCROLLS);
        reader.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                String url = request.getUrl().toString();
                return !url.startsWith(LOCAL_ASSETS) || url.startsWith(LOCAL_ASSETS + "translation");
            }
        });
        setContentView(reader);
        reader.loadUrl(LOCAL_ASSETS + "index.html");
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
