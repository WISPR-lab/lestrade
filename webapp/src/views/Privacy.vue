<template>
  <div>
    <PageHeader />
    <v-divider></v-divider>

    <v-container class="pa-8" style="max-width: 800px;">
      <h1 class="text-h3 mb-8 mt-8 font-weight-light">Privacy Policy</h1>
      <p>Effective December 14, 2026</p>

      <p>
        LEStrADE is made by the WISPR Lab at the University of Wisconsin-Madison. It runs in your web browser.
        When you open a data export, your browser reads it and saves the results on your device.
        Your file is not sent to us or to anyone else. We cannot see it and we cannot recover it.
      </p>

      <h2>What we collect</h2>
      <p>
        Nothing. LEStrADE does not use analytics or advertising and does not set cookies.
        Because we hold no personal data about you, we have nothing to give you, correct or delete if you ask.
      </p>

      <h2>What your browser saves</h2>
      <p>
        LEStrADE saves your imported data, tags, notes and settings in your browser's storage on your device.
        This is removed when you click Delete data or Safe Exit, when you open LEStrADE again after closing all of its tabs,
        or after 3 hours without use. Closing the tab does not remove it right away; it stays on your device until one of those happens.
      </p>
      <p>
        Like other deleted files, removed data can sometimes be recovered by someone who examines your device's storage
        with forensic tools, until it is overwritten.
      </p>

      <h2>What we do not control</h2>
      <ul>
        <li>
          GitHub. The site is hosted on GitHub Pages. GitHub receives your IP address, browser type and the time of your visit.
          We do not receive these records. See
          <a href="https://docs.github.com/en/site-policy/privacy-policies/github-general-privacy-statement" target="_blank" rel="noopener">GitHub's Privacy Statement</a>.
        </li>
        <li>
          Your network. Whoever runs your internet connection can see that you visited wispr-lab.github.io, but not what you did there.
        </li>
        <li>
          Your browser. Browser extensions can read the page, including your data. The "translate this page" feature sends page text to Google or Microsoft.
          Your browser may also send sync data or crash reports, depending on its settings.
        </li>
        <li>
          Your device. Someone with access to your device, or monitoring software on it, may see what you do.
          Your browser history will show this site unless you use a private window. Your export file and any files you download remain where you saved them.
        </li>
        <li>
          Other websites. Links to other sites, and the Safe Exit button (which opens google.com), take you to sites with their own policies.
        </li>
        <li>
          Requesting your data. Asking a platform for your data may send a notice to that account's email or phone.
        </li>
        <li>
          Changes to the code. If our GitHub account were compromised, the app could be altered.
          The code is <a href="https://github.com/WISPR-lab/lestrade" target="_blank" rel="noopener">public</a>, and you can run your own copy instead.
        </li>
      </ul>

      <h2>Children</h2>
      <p>LEStrADE is not intended for children under 13.</p>

      <h2>Changes</h2>
      <p>We will post any changes on this page and update the date above.</p>

      <h2>Contact</h2>
      <p>[CONTACT EMAIL]</p>

      <h1 class="text-h3 mb-8 mt-12 font-weight-light">Terms of Use</h1>
      <p>
        LEStrADE is free and open source, and is provided as is, without warranty.
        Its results may be wrong or incomplete; for example, grouping sign-ins by device is an estimate.
        It is not legal, technical or safety advice. Only analyze data exports that belong to you or that you have permission to use.
        Licenses are in the <a href="https://github.com/WISPR-lab/lestrade" target="_blank" rel="noopener">repository</a>.
      </p>
    </v-container>
  </div>
</template>

<script>
import PageHeader from '../components/Navigation/PageHeader.vue'

export default {
  name: 'Privacy',
  components: { PageHeader },
}
</script>
